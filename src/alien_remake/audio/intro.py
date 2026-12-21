"""Render the game's real SID intro tune by emulating its own player.

**How the original plays the tune** (DISCOVERIES D-014):
``$4DB8`` (init A, run at ``SYS 16384``) points the KERNAL IRQ vector
(``$0314/$0315``) at ``$4D08`` and enables the VIC raster IRQ. That one vector
then serves **two** interrupt sources, and ``$4D08`` dispatches on which fired
by testing ``$D019 & $81``:

- **Raster IRQ** (``$D019 & $81 == $81``) → ``$4D58``: a two-phase raster-split
  sprite update. Nothing audio-related; with ``$60A8`` nonzero it acks and
  chains straight to the KERNAL (``$4D89`` → ``JMP $EA7E``).
- **CIA-1 jiffy timer IRQ** (the KERNAL's ~60 Hz tick; ``$D019`` shows no
  raster bit) → falls through to ``$4D11``, which forks on ``$60A8``:
  - ``$60A8 != 0`` (set by init B ``$8FFC`` at boot — the title/intro phase):
    ``JMP $9039``, the **music player**. Each jiffy it copies voice 3's
    envelope (``$D41C``) to the filter cutoff (``$D416``); every ``$91A1``=24
    jiffies it advances an 8-step two-voice pattern (``$91C6``/``$91CE``,
    note+octave nibbles over the chromatic table at ``$91AE``/``$91BA``),
    re-gating sawtooth voices 1+2 (control ``$20``→``$21``). Init B also sets
    attack=15 (the 8-second swell), sustain=15, routes voices 1+2 through the
    filter ($D417=$F3) and mutes voice 3 via 3OFF ($D418=$9F) — voice 3 exists
    only as the filter's envelope modulator. *This is the intro tune.*
  - ``$60A8 == 0`` (cleared by ``$702D``, entered from the "GAME SELECTION"
    screen — decoded directly from its screen-RAM text table, DISCOVERIES
    D-014 — once the player picks a mode): the real-time gameplay tick — the
    four game-update routines on an 8-jiffy counter (DECISIONS D-008)
    plus the gate-retrigger heartbeat SFX (``$4D37``/``$4DD7``).
  Either way it chains to ``JMP $EA31`` (the KERNAL service that acks the CIA).

This driver reproduces the title-phase configuration exactly: load the real
``ALIEN.prg`` at ``$2000``, call the game's own ``$4DB8`` then ``$8FFC``, then
enter ``$4D08`` once per simulated jiffy (60 Hz) with a ``$D019`` read hook
returning 0 — i.e. every simulated interrupt is a CIA tick, the branch that
carries all audio (raster ticks are audio-silent no-ops in this phase, so they
are not simulated; DECISIONS D-015). A ``$D41C`` hook feeds the synth's live
voice-3 envelope back to the player. Every ``$D400–$D418`` write is applied to
the :class:`~alien_remake.audio.sid.SidSynth` at the current stream position
(sub-jiffy write timing is collapsed to the jiffy boundary — microseconds on
real hardware). PC reaching KERNAL ROM (``$E000+``) ends a jiffy's service.

The PRG is read from ``out/`` (a derived artifact of ``alientools extract``)
and the WAVs are written under ``out/`` — sources stay untouched. By default
that is ``intro.wav`` (the 48-jiffy lead-in plus one 6120-jiffy cycle, cut
where the loop joins cleanly) and ``intro_loop.wav`` (exactly one cycle), which the game plays once and then
repeats, as the original does (DISC-372).

Run: ``python -m alien_remake.audio.intro [--seconds N] [--out out/intro.wav]``
"""

from __future__ import annotations

import argparse
import array
import wave
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .mos6502 import Cpu, MemoryBus
from .sid import SidSynth

PRG_LOAD_ADDR = 0x2000
#: Init A — installs the $4D08 IRQ vector + raster setup (run by SYS 16384).
ENTRY_INIT_IRQ = 0x4DB8
#: Init B — music init: $60A8=1, zeroes the sequencer state, seeds the SID.
ENTRY_INIT_MUSIC = 0x8FFC
#: The installed IRQ handler both interrupt sources funnel through.
IRQ_HANDLER = 0x4D08
#: PC entering KERNAL ROM means this jiffy's interrupt service is over.
KERNAL_BASE = 0xE000
#: The KERNAL programs CIA-1 Timer A for a ~60 Hz jiffy on PAL and NTSC alike.
JIFFY_HZ = 60.0

#: The tune is exactly periodic (DISC-372). Run with no input, the player's
#: whole machine state -- every byte of RAM `$0000-$CFFF` and every SID
#: register except the filter cutoff `$D416` (which only copies ENV3 each
#: jiffy, `[C $9039]`) -- is identical at jiffy 48 and jiffy 6168, and so
#: repeats every 6120 jiffies (102.0 s) forever. The first 48 jiffies (two
#: 24-jiffy note steps) are a lead-in that is never heard again. An earlier
#: note here said the pitch kept drifting past one 6144-jiffy sweep and that
#: no exact loop point existed; the measurement says otherwise.
LEAD_IN_JIFFIES = 48
CYCLE_JIFFIES = 6120
#: The lead-in plus one full cycle (102.8 s): the shortest render that holds
#: everything the tune ever plays.
DEFAULT_SECONDS = (LEAD_IN_JIFFIES + CYCLE_JIFFIES) / JIFFY_HZ

SID_BASE = 0xD400
SID_LAST = 0xD418
VIC_IRQ_FLAG = 0xD019
SID_OSC3 = 0xD41B
SID_ENV3 = 0xD41C

DEFAULT_PRG = Path("out") / "Alien (USA, Europe)_files" / "ALIEN.prg"
DEFAULT_OUT = Path("out") / "intro.wav"
#: The cycle alone, written beside ``intro.wav``: the game plays ``intro.wav``
#: once and then repeats this file, as the original repeats the cycle.
LOOP_NAME = "intro_loop.wav"


def loop_path(intro_path: Path) -> Path:
    """Where the loop file for ``intro_path`` lives (its sibling)."""
    return intro_path.with_name(LOOP_NAME)


@dataclass
class IntroRender:
    """The result of one emulated render: audio plus the captured write log."""

    sample_rate: int
    frames: int
    #: Every SID write as ``(jiffy_frame, register_offset, value)``;
    #: frame -1 = writes made by the init routines before the first jiffy.
    sid_writes: list[tuple[int, int, int]]
    synth: SidSynth
    #: ``frame_ends[f]`` = number of samples rendered once jiffy ``f`` is done.
    frame_ends: list[int]


def load_prg(path: Path) -> tuple[int, bytes]:
    """Read a CBM PRG file → (load address, body bytes)."""
    raw = path.read_bytes()
    if len(raw) < 3:
        raise ValueError(f"{path} is too short to be a PRG file")
    return raw[0] | (raw[1] << 8), raw[2:]


class IntroStream:
    """The original player, run one jiffy at a time, for live playback.

    :func:`render_intro` renders a fixed length up front for the WAV files; a
    backend that plays the tune *live* (the Android proof of concept) instead
    needs the same emulation a jiffy at a time, for as long as the title is
    up. Both go through this class, so they cannot drift apart: the batch
    render is literally this loop run ``n`` times. Run past one cycle, the
    player repeats itself exactly (DISC-372), so live playback needs no splice.
    """

    def __init__(self, prg_path: Path = DEFAULT_PRG, *, sample_rate: int = 44_100) -> None:
        load_addr, body = load_prg(prg_path)
        if load_addr != PRG_LOAD_ADDR:
            raise ValueError(
                f"expected ALIEN.prg to load at ${PRG_LOAD_ADDR:04X}, "
                f"got ${load_addr:04X}"
            )
        self.sample_rate = sample_rate
        bus = MemoryBus()
        bus.load(load_addr, body)
        self.synth = synth = SidSynth(sample_rate=sample_rate)
        #: The jiffy being serviced; init-phase writes are logged as frame -1.
        self.frame = -1
        #: Every SID write as ``(jiffy_frame, register_offset, value)``.
        self.writes: list[tuple[int, int, int]] = []
        # The CPU cycle the envelopes were last brought up to inside this IRQ:
        # each SID access first runs them for the cycles since (PV-46), so the
        # player's gate-off, four stores and gate-on (`$9135`-`$9149`, 26
        # cycles) let the release act as it does on the chip.
        self._synced = 0

        def sync_envelopes() -> None:
            synth.advance_envelopes(cpu.cycles - self._synced)
            self._synced = cpu.cycles

        def on_write(addr: int, value: int) -> None:
            if SID_BASE <= addr <= SID_LAST:
                if self.frame >= 0:
                    sync_envelopes()
                synth.write(addr - SID_BASE, value)
                self.writes.append((self.frame, addr - SID_BASE, value))

        def read_env3() -> int:
            sync_envelopes()
            return synth.env3

        bus.write_listener = on_write
        # Every simulated interrupt is a CIA jiffy tick: $D019 reads "no raster
        # IRQ pending", steering $4D08 down the music/game-tick branch (see
        # module docs; the raster branch is an audio-silent no-op in the intro
        # phase).
        bus.read_hooks[VIC_IRQ_FLAG] = lambda: 0x00
        # The player modulates the filter with voice 3's envelope each jiffy.
        bus.read_hooks[SID_ENV3] = read_env3
        bus.read_hooks[SID_OSC3] = lambda: 0x00  # unused on the intro path

        self._cpu = cpu = Cpu(bus)
        # The game's own boot-time init, exactly as SYS 16384 runs it.
        cpu.call(ENTRY_INIT_IRQ, max_instructions=1_000)
        cpu.call(ENTRY_INIT_MUSIC, max_instructions=10_000)
        self._samples_per_frame = sample_rate / JIFFY_HZ
        self._pending = 0.0

    def step(self) -> int:
        """Service one jiffy and synthesize its audio; return samples added."""
        self.frame += 1
        cpu = self._cpu
        self._synced = cpu.cycles
        cpu.pc = IRQ_HANDLER
        cpu.run(stop=lambda pc: pc >= KERNAL_BASE, max_instructions=200_000)
        self._pending += self._samples_per_frame
        whole = int(self._pending)
        self._pending -= whole
        self.synth.render(whole)
        return whole

    def take_pcm16(self) -> bytes:
        """Hand over (and forget) the samples rendered so far, as 16-bit PCM.

        Live playback calls this after each batch of :meth:`step` so memory
        stays flat however long the title is up; the write log is the one
        thing that still grows, and is cleared here too.
        """
        pcm16 = self.synth.pcm16()
        self.synth.pcm.clear()
        self.writes.clear()
        return pcm16


def render_intro(
    prg_path: Path = DEFAULT_PRG,
    *,
    seconds: float = DEFAULT_SECONDS,
    sample_rate: int = 44_100,
) -> IntroRender:
    """Emulate the original player for ``seconds`` and synthesize the audio."""
    stream = IntroStream(prg_path, sample_rate=sample_rate)
    n_frames = round(seconds * JIFFY_HZ)
    frame_ends: list[int] = []
    for _ in range(n_frames):
        stream.step()
        frame_ends.append(len(stream.synth.pcm))
    return IntroRender(
        sample_rate=sample_rate,
        frames=n_frames,
        sid_writes=stream.writes,
        synth=stream.synth,
        frame_ends=frame_ends,
    )


def _write_pcm16(out_path: Path, sample_rate: int, pcm16: bytes) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm16)


def write_wav(render: IntroRender, out_path: Path) -> None:
    """Write the render's PCM as a mono 16-bit WAV under ``out_path``."""
    _write_pcm16(out_path, render.sample_rate, render.synth.pcm16())


#: How far past the first cycle's end ``write_intro`` may move the cut, and
#: the half-width (samples) of the window it compares there. The machine state
#: repeats exactly, but the synth's oscillator phases do not (a voice's phase
#: after 6120 jiffies is whatever its frequency makes it), so cutting at the
#: jiffy boundary would leave a step in the waveform at each repeat. Any start
#: point inside the cycle is an equally faithful loop; this picks the one
#: where the audio one cycle later matches it best.
SPLICE_SEARCH_JIFFIES = 120
SPLICE_WINDOW = 32


def _best_splice(pcm: Sequence[float], start: int, span: int, period: int) -> int:
    """The sample in ``[start, start + span)`` whose neighbourhood best matches
    the audio ``period`` samples later (least summed squared difference over
    ``SPLICE_WINDOW`` samples either side)."""
    w = SPLICE_WINDOW

    def sq(i: int) -> float:
        d = pcm[i + period] - pcm[i]
        return d * d

    cost = sum(sq(i) for i in range(start - w, start + w))
    best, best_cost = start, cost
    for s in range(start + 1, start + span):
        cost += sq(s + w - 1) - sq(s - w - 1)
        if cost < best_cost:
            best, best_cost = s, cost
    return best


def write_intro(
    prg_path: Path = DEFAULT_PRG,
    out_path: Path = DEFAULT_OUT,
    *,
    sample_rate: int = 44_100,
) -> IntroRender:
    """Write ``intro.wav`` (lead-in + one cycle) and its loop file (one cycle).

    One continuous render is cut twice: ``intro.wav`` runs from the start to
    a point just past the lead-in and first cycle, and the loop file is the
    next cycle exactly (DISC-372). So ``intro.wav`` flows straight into the
    loop with no seam, and the loop's end meets its own start where the
    waveforms agree (:data:`SPLICE_SEARCH_JIFFIES`).
    """
    render = render_intro(
        prg_path, seconds=SPLICE_RENDER_JIFFIES / JIFFY_HZ,
        sample_rate=sample_rate,
    )
    cut, period = splice(render.synth.pcm, render.frame_ends, sample_rate)
    pcm = render.synth.pcm16()
    _write_pcm16(out_path, sample_rate, pcm[: cut * 2])
    _write_pcm16(loop_path(out_path), sample_rate, pcm[cut * 2 : (cut + period) * 2])
    return render


#: How many jiffies :func:`write_intro` renders: the lead-in, two cycles and
#: the splice search window past the first cycle's end, plus one.
SPLICE_RENDER_JIFFIES = (
    LEAD_IN_JIFFIES + 2 * CYCLE_JIFFIES + SPLICE_SEARCH_JIFFIES + 1
)


def splice(pcm: Sequence[float], frame_ends: Sequence[int],
           sample_rate: int) -> tuple[int, int]:
    """Where ``intro.wav`` ends and the loop begins, and the loop's length.

    ``pcm`` and ``frame_ends`` are a render of at least
    :data:`SPLICE_RENDER_JIFFIES` from the start. Shared by
    :func:`write_intro` and :class:`IntroLoop`, so the desktop's files and the
    phone's loop are cut at the same sample.
    """
    first = LEAD_IN_JIFFIES + CYCLE_JIFFIES
    # 6120 jiffies at 60 Hz is exactly 102 s, a whole number of samples.
    period = CYCLE_JIFFIES * sample_rate // int(JIFFY_HZ)
    start = frame_ends[first - 1]
    span = frame_ends[first + SPLICE_SEARCH_JIFFIES - 1] - start
    return _best_splice(pcm, start, span, period), period


class IntroLoop:
    """The title tune as a stream that stops emulating once it can loop.

    For a backend that cannot load ``intro.wav`` (the Android build). It plays
    the same thing the desktop plays — the lead-in once, then the cycle
    forever (DISC-372), cut by :func:`splice` — but it gets there live: the
    player is emulated jiffy by jiffy (:class:`IntroStream`) until
    :data:`SPLICE_RENDER_JIFFIES` exist, then the emulator is dropped and the
    stream loops the samples it kept. With ``cache_dir`` the two cuts are
    written there as ``intro.wav`` / ``intro_loop.wav`` (the desktop's own
    format) and read back next time, so later runs emulate nothing.

    :meth:`restart` goes back to the first sample, as the desktop does each
    time the tune starts again.
    """

    def __init__(self, prg_path: Path = DEFAULT_PRG, *,
                 cache_dir: Path | None = None,
                 sample_rate: int = 44_100) -> None:
        self.sample_rate = sample_rate
        self._cache = cache_dir
        self._pos = 0                       # next sample to hand out
        self._pending = 0.0
        self._intro: bytes | None = None    # set once cut (or cached)
        self._loop: bytes | None = None
        self._stream: IntroStream | None = None
        # Kept until the cut: 12409 jiffies of doubles is ~73 MB, a Python
        # list of the same floats about four times that.
        self._pcm = array.array("d")
        self._pcm16 = bytearray()
        self._frame_ends: list[int] = []
        if cache_dir is not None:
            intro, loop = cache_dir / DEFAULT_OUT.name, cache_dir / LOOP_NAME
            if intro.exists() and loop.exists():
                got = _read_pcm16(intro, sample_rate), _read_pcm16(loop, sample_rate)
                if got[0] is not None and got[1]:
                    self._intro, self._loop = got[0], got[1]
        if self._intro is None:
            self._stream = IntroStream(prg_path, sample_rate=sample_rate)

    @property
    def emulating(self) -> bool:
        """Whether the player is still being emulated (no loop yet)."""
        return self._intro is None

    def restart(self) -> None:
        self._pos = 0
        self._pending = 0.0

    def take(self, jiffies: int) -> bytes:
        """The next ``jiffies`` of audio as 16-bit PCM."""
        self._pending += jiffies * self.sample_rate / JIFFY_HZ
        n = int(self._pending)
        self._pending -= n
        end = self._pos + n
        # Emulate ahead by the splice window: the cut is only known once
        # :data:`SPLICE_RENDER_JIFFIES` exist, and nothing past it may have been
        # handed out by then, or the first pass would play the continuous
        # render there instead of the desktop's loop.
        ahead = int((SPLICE_SEARCH_JIFFIES + 2) * self.sample_rate / JIFFY_HZ) + 1
        while self._intro is None and len(self._pcm16) < (end + ahead) * 2:
            self._emulate_one()
        if self._intro is None:
            out = bytes(self._pcm16[self._pos * 2:end * 2])
        else:
            out = self._looped(self._pos, n)
        self._pos = end
        return out

    def _emulate_one(self) -> None:
        stream = self._stream
        assert stream is not None
        stream.step()
        self._pcm.extend(stream.synth.pcm)
        self._pcm16 += stream.take_pcm16()
        self._frame_ends.append(len(self._pcm))
        if len(self._frame_ends) >= SPLICE_RENDER_JIFFIES:
            cut, period = splice(self._pcm, self._frame_ends, self.sample_rate)
            self._intro = bytes(self._pcm16[: cut * 2])
            self._loop = bytes(self._pcm16[cut * 2:(cut + period) * 2])
            self._stream, self._pcm, self._pcm16 = None, array.array("d"), bytearray()
            self._frame_ends = []
            if self._cache is not None:
                _write_pcm16(self._cache / DEFAULT_OUT.name, self.sample_rate, self._intro)
                _write_pcm16(self._cache / LOOP_NAME, self.sample_rate, self._loop)

    def _looped(self, pos: int, n: int) -> bytes:
        intro, loop = self._intro, self._loop
        assert intro is not None and loop is not None
        out = bytearray()
        at = pos * 2
        want = n * 2
        while want:
            if at < len(intro):
                piece = intro[at:at + want]
            else:
                off = (at - len(intro)) % len(loop)
                piece = loop[off:off + want]
            out += piece
            at += len(piece)
            want -= len(piece)
        return bytes(out)


def _read_pcm16(path: Path, sample_rate: int) -> bytes | None:
    """A mono 16-bit WAV's frames, or None if it is not one at ``sample_rate``."""
    try:
        with wave.open(str(path), "rb") as wav:
            if (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) != (
                1, 2, sample_rate,
            ):
                return None
            return wav.readframes(wav.getnframes())
    except (OSError, EOFError, wave.Error):
        return None


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="alien-intro",
        description=(
            "Render the original C64 'Alien' intro tune to a WAV by emulating "
            "the game's own SID player (DECISIONS D-010 #3)."
        ),
    )
    parser.add_argument(
        "--prg",
        type=Path,
        default=DEFAULT_PRG,
        help="path to the extracted ALIEN.prg (default: %(default)s)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help="output WAV path (default: %(default)s)",
    )
    parser.add_argument(
        "--seconds",
        type=float,
        default=None,
        help="render only this many seconds to --out (default: write the "
        "lead-in + one cycle, and the cycle alone beside it)",
    )
    parser.add_argument(
        "--rate", type=int, default=44_100, help="output sample rate"
    )
    args = parser.parse_args(argv)

    if args.seconds is None:
        result = write_intro(args.prg, args.out, sample_rate=args.rate)
        print(f"wrote {loop_path(args.out)}: the {CYCLE_JIFFIES}-jiffy cycle")
        with wave.open(str(args.out)) as wav:
            seconds = wav.getnframes() / wav.getframerate()
    else:
        result = render_intro(
            args.prg, seconds=args.seconds, sample_rate=args.rate
        )
        write_wav(result, args.out)
        seconds = args.seconds
    peak = max((abs(s) for s in result.synth.pcm), default=0.0)
    print(
        f"wrote {args.out}: {seconds:.2f}s at {args.rate} Hz "
        f"({result.frames} jiffies, {len(result.synth.pcm)} samples, "
        f"{len(result.sid_writes)} SID register writes, peak {peak:.2f})"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - module entry point
    raise SystemExit(main())
