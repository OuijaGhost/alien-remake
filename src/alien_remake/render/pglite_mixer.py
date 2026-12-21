"""`pygame.mixer` for :mod:`render.pglite`: the game's effects, mixed in numpy.

The desktop plays its effects through SDL_mixer (`render/audio.py`,
`audio/samples.py`): a `Sound` per effect, `play(loops=...)` onto one of
eight channels, `stop()`. This module is that much of the mixer and no more,
so the desktop's audio code runs on the phone unchanged; the host pulls the
mixed signal with :func:`pull` and plays it (an Android `AudioTrack`).

What it reproduces of SDL_mixer, so the same calls give the same signal:

* a `Sound` holds 16-bit PCM in the mixer's own layout. The game's effects are
  rendered at the mixer's rate and mono (`sfx.EXPORT_SAMPLE_RATE`, the SID is
  a mono chip), so loading one is a copy; `tests/test_pglite_mixer.py` checks
  the bytes against `pygame.mixer.Sound.get_raw()`. Another layout is
  converted (channels averaged or duplicated, rate by linear interpolation —
  SDL's own resampler is not reproduced; only supplied recordings need it);
* eight channels; `play` takes the first idle one and returns None when all
  are busy, as `Mix_PlayChannel(-1, ...)` does;
* each channel is scaled by its volume (0..128) with integer arithmetic and
  the sum is clipped to 16 bits, as `SDL_MixAudioFormat` does.

**A sink.** Pulling the mix through Python costs the game loop the
interpreter lock on every chunk (measured on the phone: 150 calls a second
took the frame from 15 ms to 24 ms). So the host may instead give a *sink*
(:func:`set_sink`): this module then only tells it which clip starts on which
channel and which channel stops, and the host mixes those same clips itself
with the same arithmetic. Which channel is idle is then worked out from the
clock (a clip's own length), since no samples pass through here.

`pygame.mixer.music` is not here: the title tune has its own stream on the
phone (`audio.intro.IntroLoop`).
"""

from __future__ import annotations

import io
import threading
import time
import wave
from typing import Any, Protocol

import numpy as np
import numpy.typing as npt

MAX_VOLUME = 128
CHANNELS = 8

_lock = threading.Lock()
#: (frequency, size, channels) once open, as `pygame.mixer.get_init`.
_init: tuple[int, int, int] | None = None
_requested: tuple[int, int, int] = (44100, -16, 2)


class Sink(Protocol):
    """The host's own mixer (see the module docstring)."""

    def load(self, sound_id: int, pcm: bytes, channels: int) -> None: ...
    def play(self, channel: int, sound_id: int, loops: int, volume: int) -> None: ...
    def stop(self, channel: int) -> None: ...


_sink: Sink | None = None
_next_id = 0


def set_sink(sink: Sink | None) -> None:
    """Hand the mixing to ``sink`` (None takes it back). Stops everything."""
    global _sink
    with _lock:
        for channel in _channels:
            channel._clear()
        _sink = sink


class error(RuntimeError):
    """`pygame.error` (replaced by pglite's own on install)."""


def pre_init(frequency: int = 44100, size: int = -16, channels: int = 2,
             *_: Any, **__: Any) -> None:
    global _requested
    _requested = (int(frequency), int(size), int(channels))


def init(frequency: int | None = None, size: int | None = None,
         channels: int | None = None, *_: Any, **__: Any) -> None:
    """Open the mixer. A no-op when already open, as SDL_mixer's is."""
    global _init
    if _init is not None:
        return
    f, s, c = _requested
    f = int(frequency) if frequency else f
    s = int(size) if size else s
    c = int(channels) if channels else c
    if s != -16:
        raise error("pglite mixes signed 16-bit only")
    _init = (f, s, 2 if c >= 2 else 1)


def get_init() -> tuple[int, int, int] | None:
    return _init


def quit() -> None:  # noqa: A001 - pygame's name
    global _init
    with _lock:
        for channel in _channels:
            channel._clear()
        _init = None


def _require() -> tuple[int, int, int]:
    if _init is None:
        raise error("mixer not initialized")
    return _init


def _read_wav(source: Any) -> tuple[npt.NDArray[Any], int]:
    """16-bit PCM frames as [n, channels] int16, and the rate."""
    with wave.open(source, "rb") as w:
        if w.getsampwidth() != 2:
            raise error("only 16-bit wav files")
        rate, chans = w.getframerate(), w.getnchannels()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    return data.reshape(-1, chans), rate


def _to_layout(frames: npt.NDArray[Any], rate: int,
               want_rate: int, want_chans: int) -> npt.NDArray[Any]:
    """``frames`` in the mixer's layout. The same layout is a plain copy."""
    out = frames.astype(np.int32)
    if out.shape[1] != want_chans:
        if want_chans == 1:
            out = out.sum(axis=1, keepdims=True) // out.shape[1]
        else:
            out = np.repeat(out[:, :1], want_chans, axis=1)
    if rate != want_rate and len(out):
        n = max(1, round(len(out) * want_rate / rate))
        x = np.linspace(0.0, len(out) - 1, n)
        base = np.arange(len(out))
        out = np.stack(
            [np.interp(x, base, out[:, c]) for c in range(out.shape[1])], axis=1
        ).round().astype(np.int32)
    return np.ascontiguousarray(out.astype(np.int16))


class Sound:
    """`pygame.mixer.Sound`: one effect's PCM, in the mixer's layout."""

    def __init__(self, file: Any = None, *, buffer: Any = None) -> None:
        rate, _size, chans = _require()
        if buffer is not None:
            raw = np.frombuffer(bytes(buffer), dtype="<i2").reshape(-1, chans)
            self._pcm = np.ascontiguousarray(raw)
        else:
            if isinstance(file, (bytes, bytearray)):
                file = io.BytesIO(bytes(file))
            try:
                frames, file_rate = _read_wav(file)
            except (wave.Error, EOFError, OSError) as exc:
                raise error(str(exc)) from exc
            self._pcm = _to_layout(frames, file_rate, rate, chans)
        self._rate = rate
        self._volume = MAX_VOLUME
        global _next_id
        _next_id += 1
        self._id = _next_id
        self._sunk: Sink | None = None      # the sink that has this clip

    def play(self, loops: int = 0, maxtime: int = 0, fade_ms: int = 0) -> Channel | None:
        with _lock:
            for channel in _channels:
                channel._expire()
                if channel._sound is None:
                    channel._start(self, loops)
                    return channel
        return None

    def stop(self) -> None:
        with _lock:
            for channel in _channels:
                if channel._sound is self:
                    channel._clear()

    def set_volume(self, value: float) -> None:
        self._volume = max(0, min(MAX_VOLUME, int(float(value) * MAX_VOLUME)))

    def get_volume(self) -> float:
        return self._volume / MAX_VOLUME

    def get_length(self) -> float:
        return len(self._pcm) / self._rate

    def get_raw(self) -> bytes:
        return self._pcm.tobytes()

    def get_num_channels(self) -> int:
        with _lock:
            return sum(1 for c in _channels if c._sound is self)


class Channel:
    """`pygame.mixer.Channel`: one voice of the mix."""

    def __init__(self, index: int) -> None:
        self._index = index
        self._sound: Sound | None = None
        self._pos = 0
        self._loops = 0
        self._volume = MAX_VOLUME
        self._ends_at: float | None = None

    def _start(self, sound: Sound, loops: int) -> None:
        self._sound = sound
        self._pos = 0
        self._loops = loops
        self._volume = MAX_VOLUME      # pygame resets it on every play
        sink = _sink
        if sink is not None:
            if sound._sunk is not sink:
                sink.load(sound._id, sound.get_raw(), _require()[2])
                sound._sunk = sink
            # With a sink no samples pass through here, so the end of a clip
            # that is not looping for ever is told by the clock.
            self._ends_at = (None if loops < 0 else
                             time.perf_counter() + sound.get_length() * (loops + 1))
            sink.play(self._index, sound._id, loops,
                      self._volume * sound._volume // MAX_VOLUME)

    def _clear(self) -> None:
        if self._sound is not None and _sink is not None:
            _sink.stop(self._index)
        self._sound = None
        self._pos = 0

    def _expire(self) -> None:
        """With a sink: notice that this channel's clip has played out."""
        if (_sink is not None and self._sound is not None
                and self._ends_at is not None
                and time.perf_counter() >= self._ends_at):
            self._sound = None      # it ended by itself: nothing to stop
            self._pos = 0

    def stop(self) -> None:
        with _lock:
            self._clear()

    def get_busy(self) -> bool:
        self._expire()
        return self._sound is not None

    def set_volume(self, value: float, *_: Any) -> None:
        self._volume = max(0, min(MAX_VOLUME, int(float(value) * MAX_VOLUME)))

    def get_volume(self) -> float:
        return self._volume / MAX_VOLUME

    def get_sound(self) -> Sound | None:
        return self._sound

    def _take(self, frames: int, chans: int) -> npt.NDArray[Any] | None:
        """The next ``frames`` of this voice, zero-padded where it ends."""
        sound = self._sound
        if sound is None:
            return None
        pcm = sound._pcm
        if len(pcm) == 0:
            self._clear()
            return None
        out: npt.NDArray[Any] = np.zeros((frames, chans), dtype=np.int32)
        filled = 0
        while filled < frames:
            take = min(frames - filled, len(pcm) - self._pos)
            out[filled:filled + take] = pcm[self._pos:self._pos + take]
            filled += take
            self._pos += take
            if self._pos >= len(pcm):
                if self._loops == 0:
                    self._clear()
                    break
                if self._loops > 0:
                    self._loops -= 1
                self._pos = 0
        volume = self._volume * sound._volume // MAX_VOLUME
        if volume != MAX_VOLUME:
            # SDL_MixAudioFormat: sample * volume / 128, truncated toward zero.
            out = np.trunc(out * volume / MAX_VOLUME).astype(np.int32)
        return out


_channels = [Channel(i) for i in range(CHANNELS)]


def get_num_channels() -> int:
    return CHANNELS


def get_busy() -> bool:
    return any(c.get_busy() for c in _channels)


def stop() -> None:
    with _lock:
        for channel in _channels:
            channel._clear()


def find_channel(force: bool = False) -> Channel | None:
    for channel in _channels:
        channel._expire()
        if channel._sound is None:
            return channel
    return _channels[0] if force else None


def channel(index: int) -> Channel:
    return _channels[index]


def pull(frames: int) -> bytes | None:
    """The next ``frames`` of the mix as little-endian 16-bit PCM, or None
    when the mixer is closed or a sink is doing the mixing. Silence when
    nothing is playing."""
    if _init is None or _sink is not None:
        return None
    chans = _init[2]
    with _lock:
        parts = [c._take(frames, chans) for c in _channels]
    live = [p for p in parts if p is not None]
    if not live:
        return bytes(frames * chans * 2)
    total = live[0]
    for part in live[1:]:
        total = total + part
    return bytes(np.clip(total, -32768, 32767).astype("<i2").tobytes())


class _Music:
    """`pygame.mixer.music`: not played here (the phone streams the tune)."""

    def load(self, *_: Any, **__: Any) -> None:
        raise error("pglite has no mixer.music")

    def play(self, *_: Any, **__: Any) -> None: ...
    def queue(self, *_: Any, **__: Any) -> None: ...
    def stop(self) -> None: ...
    def get_busy(self) -> bool: return False
    def set_volume(self, _: float) -> None: ...


music = _Music()
