"""Approximate software MOS 6581 (SID) synthesizer.

Turns a stream of SID register writes (offsets ``$00–$18`` from ``$D400``) into
mono float PCM. Good enough to reproduce the intro tune's pitches, rhythm,
envelopes, and filter sweep from the *real* register writes captured by the
emulated player; **not** a cycle-exact SID. Deliberate approximations (all
recorded in DECISIONS D-015):

- **Oscillators** — naive (non-band-limited) triangle/sawtooth/pulse from a
  normalized phase accumulator; ``f_hz = reg * clock / 2**24`` with the PAL
  clock (985 248 Hz). Aliasing is audible only far above this tune's range.
- **Noise** — the real 23-bit LFSR (feedback taps 22/17, output bits
  22,20,16,13,11,7,4,2), clocked at the oscillator's bit-19 rate.
- **Combined waveforms** — approximated as the minimum of the selected outputs
  (the 6581's analog bus fight is not modelled). Unused by this game's players.
- **Ring-mod / sync** (control bits 1–2) — ignored; the game never sets them.
- **ADSR** — the chip's own: an 8-bit counter stepped every rate period of
  phi2 cycles (``RATE_PERIODS``), linear attack, decay/release slowed by the
  piecewise "exponential" divider, the 15-bit rate-counter wrap kept (PV-46,
  DISC-370; was a smooth exponential stand-in).
  Re-gating resumes from the *current* level — the behaviour the intro tune's
  slow 8-second swell depends on (each note re-gates within microseconds, so
  the envelope keeps climbing across notes).
- **Filter** — one Chamberlin state-variable filter with the common linear
  6581 cutoff approximation ``fc ≈ 30 + FC * 5.8`` Hz (clamped for stability),
  LP/BP/HP mode bits, per-voice routing ($D417) and the 3OFF voice-3 mute
  ($D418 bit 7) honoured. The intro tune *depends* on the filter: voices 1+2
  are routed through it and voice 3 — muted by 3OFF — exists only so its
  envelope (readable at $D41C) can modulate the cutoff every jiffy. Resonance
  is floored at ``q=0.5`` (DECISIONS D-016) rather than following the chip's
  register linearly to its self-oscillating extreme: this tune sets resonance
  to its max *and* rewrites the cutoff every jiffy, and a naive digital SVF at
  that combination rings into runaway peaks a bounded analog filter wouldn't
  produce — audible as hard clipping that swamped the sustained pad under
  harsh crackle (caught by a human listen, not the unit tests, which only
  checked boundedness). Final mixdown is a ``tanh`` soft-knee rather than a
  hard clamp, for the same reason.

Stdlib-only; no pygame.
"""

from __future__ import annotations

import array
import math

#: PAL C64 system clock, the reference for the SID frequency formula.
PAL_CLOCK_HZ = 985_248.0

#: 6581 attack times (ms), indexed by the attack nibble 0–15 (published data).
ATTACK_MS: tuple[int, ...] = (
    2, 8, 16, 24, 38, 56, 68, 80, 100, 250, 500, 800, 1000, 3000, 5000, 8000,
)
#: Decay/release times are 3x the attack time at the same index (published).
DECAY_RELEASE_MS: tuple[int, ...] = tuple(3 * t for t in ATTACK_MS)

_IDLE, _ATTACK, _DECAY, _RELEASE = range(4)


#: The 6581's envelope rate-counter periods in phi2 cycles, indexed by the
#: attack / decay / release nibble (the chip's 15-bit comparator values plus
#: one; resid's ``rate_counter_period``). One envelope step per period; the
#: published ATTACK_MS times are these x 255 steps / 1 MHz.
RATE_PERIODS: tuple[int, ...] = (
    9, 32, 63, 95, 149, 220, 267, 313,
    392, 977, 1954, 3126, 3907, 11720, 19532, 31251,
)
#: Decay and release slow down as the 8-bit counter falls: on reaching each
#: level the chip divides further rate ticks by this period (the "exponential"
#: counter, a piecewise approximation of an exponential curve).
_EXP_PERIOD_AT: dict[int, int] = {255: 1, 93: 2, 54: 4, 26: 8, 14: 16, 6: 30, 0: 1}
_RATE_WRAP = 0x8000  # the rate counter is 15 bits


class _Envelope:
    """One voice's ADSR generator, stepped as the 6581 does - **PV-46.**

    An 8-bit counter (``counter``, read back as ENV3 at ``$D41C``) moves one
    step per rate period of phi2 cycles. Attack climbs linearly to 255; decay
    falls to ``sustain * $11`` and release to 0, both through the exponential
    divider of ``_EXP_PERIOD_AT``. Re-gating resumes from the current count.
    The rate counter is never reset on a rate change, so lowering the period
    below the running count makes it wrap at 15 bits first (the chip's "ADSR
    delay"); the intro sweeps voice 3's decay nibble every jiffy, so this is
    kept. The title music copies the counter into the filter cutoff
    ([C $9039]), which is how its 87-value sweep was matched (DISC-370).
    """

    def __init__(self, sample_rate: int, clock_hz: float = PAL_CLOCK_HZ) -> None:
        self._cycles_per_sample = clock_hz / float(sample_rate)
        self._cycle_frac = 0.0
        self.counter = 0
        self._state = _RELEASE
        self._rate = 0
        self._exp_counter = 0
        self._exp_period = 1
        self._attack = 0
        self._decay = 0
        self._sustain = 0
        self._release = 0
        self._period = RATE_PERIODS[0]
        # Cycles already run by `advance` that the next samples must not
        # run again, so the envelope's clock stays the stream's clock.
        self._ahead = 0

    @property
    def level(self) -> float:
        return self.counter / 255.0

    def _set_period(self) -> None:
        state = self._state
        nib = (
            self._attack if state == _ATTACK
            else self._decay if state == _DECAY
            else self._release
        )
        self._period = RATE_PERIODS[nib]

    def set_ad(self, value: int) -> None:
        self._attack = (value >> 4) & 0x0F
        self._decay = value & 0x0F
        self._set_period()

    def set_sr(self, value: int) -> None:
        self._sustain = ((value >> 4) & 0x0F) * 0x11
        self._release = value & 0x0F
        self._set_period()

    def gate_on(self) -> None:
        """Gate on: attack from the current count - **[C $9039]**.

        R-20's "ENV3 is always zero" (which once made this ignore a same-jiffy
        gate-off/gate-on pair) was a sampling artefact of the dummy sound
        device; the player copies ENV3 into the filter cutoff every call
        (``9039 LDA $D41C / 903C STA $D416``) and the WAV-device capture shows
        that cutoff sweeping through 87 values (DISC-368).
        """
        self._state = _ATTACK
        self._set_period()

    def gate_off(self) -> None:
        self._state = _RELEASE
        self._set_period()

    def _tick(self) -> None:
        """One rate-period expiry."""
        state = self._state
        if state == _ATTACK:
            self._exp_counter = 0
            self.counter = (self.counter + 1) & 0xFF
            if self.counter == 0xFF:
                self._state = _DECAY
                self._set_period()
        else:
            self._exp_counter += 1
            if self._exp_counter < self._exp_period:
                return
            self._exp_counter = 0
            if state == _DECAY:
                if self.counter != self._sustain and self.counter:
                    self.counter -= 1
            elif self.counter:
                self.counter -= 1
        period = _EXP_PERIOD_AT.get(self.counter)
        if period is not None:
            self._exp_period = period

    def advance(self, cycles: int) -> None:
        """Run ``cycles`` phi2 cycles now, ahead of the sample stream.

        The intro driver calls this between SID writes made inside one IRQ,
        so a gate-off and the gate-on 26 cycles later see the release the
        chip runs in between (PV-46). The cycles are taken back from the
        following samples.
        """
        if cycles > 0:
            self._run(cycles)
            self._ahead += cycles

    def step(self) -> float:
        """Advance one output sample's worth of phi2 cycles; return the level."""
        frac = self._cycle_frac + self._cycles_per_sample
        cycles = int(frac)
        self._cycle_frac = frac - cycles
        if self._ahead:
            used = min(self._ahead, cycles)
            self._ahead -= used
            cycles -= used
        if cycles:
            self._run(cycles)
        return self.counter / 255.0

    def _run(self, cycles: int) -> None:
        rate = self._rate
        while cycles:
            period = self._period
            # Cycles until the counter next equals the period (through the
            # 15-bit wrap if it is already past it).
            need = period - rate if rate < period else _RATE_WRAP - rate + period
            if need > cycles:
                rate = (rate + cycles) % _RATE_WRAP
                break
            cycles -= need
            rate = 0
            self._tick()
        self._rate = rate


class _Voice:
    """One SID voice: oscillator + envelope."""

    def __init__(self, sample_rate: int, clock_hz: float) -> None:
        self._fs = float(sample_rate)
        self._clock = clock_hz
        self.freq = 0  # 16-bit frequency register
        self.pw = 0    # 12-bit pulse-width register
        self.control = 0
        self.env = _Envelope(sample_rate, clock_hz)
        self._phase = 0.0
        self._noise_phase = 0.0
        self._lfsr = 0x7FFFFF
        self._noise_out = 0.0

    def set_control(self, value: int) -> None:
        old = self.control
        self.control = value & 0xFF
        if (value ^ old) & 0x01:  # gate bit edge
            if value & 0x01:
                self.env.gate_on()
            else:
                self.env.gate_off()
        if value & 0x08:  # test bit: reset oscillator + noise generator
            self._phase = 0.0
            self._noise_phase = 0.0
            self._lfsr = 0x7FFFFF

    def _clock_lfsr(self) -> None:
        bit = ((self._lfsr >> 22) ^ (self._lfsr >> 17)) & 1
        self._lfsr = ((self._lfsr << 1) | bit) & 0x7FFFFF
        lfsr = self._lfsr
        value = (
            (((lfsr >> 22) & 1) << 7)
            | (((lfsr >> 20) & 1) << 6)
            | (((lfsr >> 16) & 1) << 5)
            | (((lfsr >> 13) & 1) << 4)
            | (((lfsr >> 11) & 1) << 3)
            | (((lfsr >> 7) & 1) << 2)
            | (((lfsr >> 4) & 1) << 1)
            | ((lfsr >> 2) & 1)
        )
        self._noise_out = value / 127.5 - 1.0

    def step(self) -> float:
        """Advance one sample; return the raw waveform output in [-1, 1]."""
        inc = 0.0
        if not (self.control & 0x08):  # test bit holds the oscillator at 0
            inc = self.freq * self._clock / 16777216.0 / self._fs
        self._phase += inc
        if self._phase >= 1.0:
            self._phase -= math.floor(self._phase)
        # The noise LFSR clocks on oscillator bit 19, i.e. 16x the fundamental.
        self._noise_phase += inc * 16.0
        while self._noise_phase >= 1.0:
            self._noise_phase -= 1.0
            self._clock_lfsr()

        select = self.control & 0xF0
        if not select:
            return 0.0
        phase = self._phase
        outs: list[float] = []
        if select & 0x10:  # triangle
            outs.append(4.0 * abs(phase - 0.5) - 1.0)
        if select & 0x20:  # sawtooth
            outs.append(2.0 * phase - 1.0)
        if select & 0x40:  # pulse
            outs.append(1.0 if phase < (self.pw & 0xFFF) / 4096.0 else -1.0)
        if select & 0x80:  # noise
            outs.append(self._noise_out)
        return min(outs)


class SidSynth:
    """Register-write-driven SID model producing mono float PCM.

    Feed writes with :meth:`write` (register offset ``0x00–0x18``), then pull
    samples with :meth:`render`; ``pcm`` accumulates every rendered sample.
    Writes take effect at the current stream position.
    """

    def __init__(
        self, sample_rate: int = 44_100, clock_hz: float = PAL_CLOCK_HZ
    ) -> None:
        self.sample_rate = sample_rate
        self.voices = (
            _Voice(sample_rate, clock_hz),
            _Voice(sample_rate, clock_hz),
            _Voice(sample_rate, clock_hz),
        )
        self.regs = bytearray(0x19)
        self.pcm: list[float] = []
        self._svf_low = 0.0
        self._svf_band = 0.0
        self._f_coef = 0.0
        self._q = 2.0
        self._recalc_filter()

    # ------------------------------------------------------------- registers

    def write(self, reg: int, value: int) -> None:
        reg &= 0x1F
        value &= 0xFF
        if reg >= len(self.regs):
            return  # $19–$1C are read-only on the chip; ignore writes
        self.regs[reg] = value
        if reg < 0x15:
            voice = self.voices[reg // 7]
            slot = reg % 7
            if slot == 0:
                voice.freq = (voice.freq & 0xFF00) | value
            elif slot == 1:
                voice.freq = (voice.freq & 0x00FF) | (value << 8)
            elif slot == 2:
                voice.pw = (voice.pw & 0x0F00) | value
            elif slot == 3:
                voice.pw = (voice.pw & 0x00FF) | ((value & 0x0F) << 8)
            elif slot == 4:
                voice.set_control(value)
            elif slot == 5:
                voice.env.set_ad(value)
            else:
                voice.env.set_sr(value)
        elif reg in (0x15, 0x16, 0x17):
            self._recalc_filter()
        # 0x18 (mode/volume) is read from self.regs during render.

    def _recalc_filter(self) -> None:
        fc_reg = ((self.regs[0x16] << 3) | (self.regs[0x15] & 0x07)) & 0x7FF
        # **[C-live, P2-15, 2026-08-02] the base matters more than the slope.**
        # A 240-sample capture of the real disk playing the intro (WarpMode off,
        # `Archive/vice-mcp/p215_sid_diff.py`) shows the tune runs with
        # `$D417 = $F3` (resonance 15, **voices 1 and 2 routed through the
        # filter**), `$D418 = $9F` (volume 15, **low-pass**, voice 3 muted) and
        # — in 100% of samples — `$D415/$D416 = $00/$00`. So the cutoff register
        # never moves for the whole piece, and **every audible voice is filtered
        # by whatever "FC = 0" means**. That single constant therefore sets the
        # intro's entire character.
        #
        # The generic `30 + FC*5.8` line put FC=0 at **30 Hz**, which crushes a
        # tune whose voices all pass through it — audibly "close but a little
        # strange". The 6581's measured minimum cutoff is an order of magnitude
        # higher, around **220 Hz**; keeping the same span to ~12 kHz at full
        # scale gives the slope below.
        fc_hz = 220.0 + fc_reg * 5.8
        fc_hz = min(fc_hz, self.sample_rate / 6.0)  # Chamberlin stability
        self._f_coef = 2.0 * math.sin(math.pi * fc_hz / self.sample_rate)
        resonance = (self.regs[0x17] >> 4) & 0x0F
        # A Chamberlin SVF self-oscillates as q -> 0; the naive 2.0-1.8*res/15
        # mapping this replaced hit q=0.2 at max resonance (this tune's setting,
        # DISCOVERIES D-016) with a *time-varying* cutoff (env3 rewrites $D416
        # every jiffy), which rang the filter into runaway peaks and hard-clipped
        # the mix instead of the sustained pad the real chip's bounded analog
        # resonance produces. Floored at 0.5 — still clearly resonant, stable
        # under a fast-changing cutoff.
        self._q = max(0.5, 2.0 - 1.5 * (resonance / 15.0))

    def advance_envelopes(self, cycles: int) -> None:
        """Run every voice's envelope ``cycles`` phi2 cycles ahead of the
        sample stream (see :meth:`_Envelope.advance`)."""
        for voice in self.voices:
            voice.env.advance(cycles)

    @property
    def env3(self) -> int:
        """Voice 3's envelope level as the chip's $D41C 8-bit readback."""
        return self.voices[2].env.counter

    @property
    def osc3(self) -> int:
        """Voice 3's oscillator output as the chip's $D41B 8-bit readback.

        On the 6581 this is the top 8 bits of voice 3's phase accumulator, run
        through the selected waveform. The attack alert (`irq_alt_handler
        $4E76`) reads it every IRQ and copies it into voices 1 and 2's
        frequency-high bytes, so voice 3 acts as a free-running LFO — which is
        why `begin_active_play` ($4F90) leaves voice 3 *ungated* on sawtooth.
        Modelled for the sawtooth case the game actually uses: the raw ramp.
        """
        return int(self.voices[2]._phase * 256.0) & 0xFF

    # ---------------------------------------------------------------- render

    def render(self, n_samples: int) -> None:
        """Append ``n_samples`` mono float samples (clamped to [-1, 1])."""
        mode_vol = self.regs[0x18]
        volume = (mode_vol & 0x0F) / 15.0
        lp = bool(mode_vol & 0x10)
        bp = bool(mode_vol & 0x20)
        hp = bool(mode_vol & 0x40)
        three_off = bool(mode_vol & 0x80)
        filt_route = self.regs[0x17] & 0x07
        f = self._f_coef
        q = self._q
        low = self._svf_low
        band = self._svf_band
        voices = self.voices
        pcm = self.pcm
        for _ in range(n_samples):
            direct = 0.0
            filt_in = 0.0
            for i in (0, 1, 2):
                voice = voices[i]
                sample = voice.step() * voice.env.step()
                if (filt_route >> i) & 1:
                    filt_in += sample
                elif i == 2 and three_off:
                    continue  # 3OFF mutes an unfiltered voice 3
                else:
                    direct += sample
            low += f * band
            high = filt_in - low - q * band
            band += f * high
            filtered = (
                (low if lp else 0.0) + (band if bp else 0.0) + (high if hp else 0.0)
            )
            # tanh: ~identity for the normal range, smoothly compressing the
            # occasional resonant filter peak instead of a hard clamp's
            # flat-top digital clipping (audible as harsh, held-note-obscuring
            # crackle) — closer to an analog chip's soft overload.
            out = math.tanh((direct + filtered) * volume / 3.0)
            pcm.append(out)
        self._svf_low = low
        self._svf_band = band

    def pcm16(self) -> bytes:
        """The accumulated PCM as little-endian signed 16-bit bytes."""
        return array.array(
            "h", (int(s * 32767.0) for s in self.pcm)
        ).tobytes()
