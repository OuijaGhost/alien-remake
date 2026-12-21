"""`render.pglite_mixer` against SDL_mixer (pygame), for what the game uses.

Box S1. The phone plays the desktop's own effect code through this mixer, so
it has to hold the same samples pygame holds and combine them as SDL does.
"""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import numpy as np
import pygame
import pytest

from alien_remake.audio import sfx
from alien_remake.core import constants
from alien_remake.render import pglite_mixer as lite

ROOT = Path(__file__).resolve().parents[1]
RATE = sfx.EXPORT_SAMPLE_RATE


@pytest.fixture()
def mixers():  # type: ignore[no-untyped-def]
    """Both mixers open the way `render.audio.init_mixer` opens one."""
    pygame.mixer.quit()
    pygame.mixer.init(frequency=RATE, size=-16, channels=1, allowedchanges=0)
    lite.quit()
    lite.init(frequency=RATE, size=-16, channels=1, allowedchanges=0)
    assert pygame.mixer.get_init() == lite.get_init() == (RATE, -16, 1)
    yield
    lite.quit()
    pygame.mixer.quit()


def _wav(samples: np.ndarray, rate: int = RATE) -> bytes:
    return sfx.wav_bytes(samples.astype("<i2").tobytes(), rate)


def _ramp(n: int, start: int = 0, step: int = 1) -> np.ndarray:
    return (start + step * np.arange(n)).astype(np.int16)


def _pulled(frames: int) -> np.ndarray:
    data = lite.pull(frames)
    assert data is not None
    return np.frombuffer(data, dtype="<i2")


def test_every_effect_loads_to_the_bytes_pygame_holds(mixers: None) -> None:
    """The game's effects, as `render.audio` loads them (a wav parsed from a
    file-like object): the same PCM in both mixers."""
    clips = {name: sfx.render(name, sample_rate=RATE)
             for name in sfx.EFFECTS if name != "heartbeat"}
    for composure in (0, 2, 4, 10):
        divider = constants.heartbeat_divider(composure)
        clips[f"heartbeat@{divider}"] = sfx.render(
            "heartbeat", sample_rate=RATE, composure=composure)
    assert len(clips) >= 6
    for name, pcm in clips.items():
        wav = sfx.wav_bytes(pcm, RATE)
        real = pygame.mixer.Sound(io.BytesIO(wav))
        ours = lite.Sound(io.BytesIO(wav))
        assert ours.get_raw() == real.get_raw() == pcm, name
        assert ours.get_length() == pytest.approx(real.get_length()), name


def test_a_wav_file_on_disk_loads_the_same(mixers: None, tmp_path: Path) -> None:
    path = tmp_path / "clip.wav"
    path.write_bytes(_wav(_ramp(5000, -2500)))
    assert lite.Sound(str(path)).get_raw() == pygame.mixer.Sound(str(path)).get_raw()


def test_stereo_is_folded_to_the_mono_mixer(mixers: None) -> None:
    import wave
    left, right = _ramp(64, 100, 10), _ramp(64, -3000, 7)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(RATE)
        w.writeframes(np.stack([left, right], axis=1).astype("<i2").tobytes())
    ours = np.frombuffer(lite.Sound(io.BytesIO(buf.getvalue())).get_raw(), "<i2")
    real = np.frombuffer(
        pygame.mixer.Sound(io.BytesIO(buf.getvalue())).get_raw(), "<i2")
    assert len(ours) == len(real) == 64
    assert np.max(np.abs(ours.astype(int) - real.astype(int))) <= 1


def test_play_once_then_silence(mixers: None) -> None:
    clip = lite.Sound(io.BytesIO(_wav(_ramp(100, 1))))
    assert lite.pull(10) == bytes(20)                 # nothing playing
    channel = clip.play()
    assert channel is not None and channel.get_busy()
    assert list(_pulled(60)) == list(range(1, 61))
    tail = _pulled(60)
    assert list(tail[:40]) == list(range(61, 101)) and not tail[40:].any()
    assert not channel.get_busy() and not lite.get_busy()


def test_loops_and_stop(mixers: None) -> None:
    clip = lite.Sound(io.BytesIO(_wav(_ramp(4, 1))))
    clip.play(loops=1)                                # twice in all
    assert list(_pulled(10)) == [1, 2, 3, 4, 1, 2, 3, 4, 0, 0]
    channel = clip.play(loops=-1)                     # until stopped
    assert list(_pulled(9)) == [1, 2, 3, 4, 1, 2, 3, 4, 1]
    clip.stop()
    assert channel is not None and not channel.get_busy()
    assert not _pulled(8).any()


def test_voices_add_and_clip_at_sixteen_bits(mixers: None) -> None:
    loud = lite.Sound(io.BytesIO(_wav(np.full(8, 30000, np.int16))))
    quiet = lite.Sound(io.BytesIO(_wav(np.full(8, -100, np.int16))))
    loud.play(); quiet.play()
    assert set(_pulled(8)) == {29900}
    loud.play(); loud.play()
    assert set(_pulled(8)) == {32767}                 # 60000 clipped
    low = lite.Sound(io.BytesIO(_wav(np.full(8, -30000, np.int16))))
    low.play(); low.play()
    assert set(_pulled(8)) == {-32768}


def test_volume_scales_as_sdl_does(mixers: None) -> None:
    clip = lite.Sound(io.BytesIO(_wav(np.array([1000, -1000, 3, -3], np.int16))))
    clip.set_volume(0.5)                              # 64 of 128
    clip.play()
    assert list(_pulled(4)) == [500, -500, 1, -1]     # truncated toward zero


def test_eight_channels_then_none(mixers: None) -> None:
    clip = lite.Sound(io.BytesIO(_wav(_ramp(1000))))
    real = pygame.mixer.Sound(io.BytesIO(_wav(_ramp(RATE))))
    assert lite.get_num_channels() == pygame.mixer.get_num_channels() == 8
    ours = [clip.play() for _ in range(9)]
    theirs = [real.play() for _ in range(9)]
    assert [c is not None for c in ours] == [c is not None for c in theirs]
    assert ours[8] is None
    clip.stop(); real.stop()
    assert clip.play() is not None


def test_closed_mixer() -> None:
    lite.quit()
    assert lite.get_init() is None and lite.pull(10) is None
    with pytest.raises(lite.error):
        lite.Sound(io.BytesIO(_wav(_ramp(4))))


@pytest.mark.skipif(not (ROOT / "out" / "charset.bin").exists(),
                    reason="needs out/charset.bin (decoded from the user's disk)")
def test_the_desktops_cue_code_sounds_through_it() -> None:
    """`render.audio.play_sound_cues`, unchanged, on pglite with the mixer on:
    a movement cue puts the movement effect's own samples in the mix."""
    result = subprocess.run(
        [sys.executable, str(Path(__file__).with_name("_mixer_checks.py"))],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ok movement cue" in result.stdout
    assert "ok looped siren" in result.stdout


class _Sink:
    """A host mixer that only writes down what it is told."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def load(self, sound_id: int, pcm: bytes, channels: int) -> None:
        self.calls.append(("load", sound_id, len(pcm), channels))

    def play(self, channel: int, sound_id: int, loops: int, volume: int) -> None:
        self.calls.append(("play", channel, sound_id, loops, volume))

    def stop(self, channel: int) -> None:
        self.calls.append(("stop", channel))


def test_a_sink_is_told_what_to_mix(mixers: None, monkeypatch: pytest.MonkeyPatch) -> None:
    """With a sink the same calls allocate the same channels; the samples go
    to the sink once per clip, and a finished clip frees its channel by the
    clock."""
    now = [100.0]
    monkeypatch.setattr(lite.time, "perf_counter", lambda: now[0])
    sink = _Sink()
    lite.set_sink(sink)
    try:
        blip = lite.Sound(io.BytesIO(_wav(_ramp(RATE // 10))))     # 0.1 s
        siren = lite.Sound(io.BytesIO(_wav(_ramp(RATE // 2))))
        a = blip.play()
        b = siren.play(loops=-1)
        c = blip.play()
        assert a is not None and b is not None and c is not None
        assert sink.calls == [
            ("load", blip._id, RATE // 10 * 2, 1), ("play", 0, blip._id, 0, 128),
            ("load", siren._id, RATE, 1), ("play", 1, siren._id, -1, 128),
            ("play", 2, blip._id, 0, 128),                         # loaded once
        ]
        assert lite.pull(100) is None                              # not mixed here
        assert a.get_busy() and b.get_busy()
        now[0] += 0.11                                             # the blips end
        assert not a.get_busy() and not c.get_busy() and b.get_busy()
        sink.calls.clear()
        d = blip.play(loops=1)                                     # twice: 0.2 s
        assert d is a                                              # channel 0 again
        now[0] += 0.15
        assert d.get_busy()
        now[0] += 0.10
        assert not d.get_busy()
        siren.stop()
        assert sink.calls == [("play", 0, blip._id, 1, 128), ("stop", 1)]
        assert not lite.get_busy()
    finally:
        lite.set_sink(None)
