"""The intro tune loops as the original does (DISC-372).

The player, run with no input, reaches the same machine state at jiffy 48 and
jiffy 6168 and so repeats a 6120-jiffy cycle forever after a 48-jiffy lead-in.
``write_intro`` cuts one continuous render into ``intro.wav`` (lead-in + one
cycle) and ``intro_loop.wav`` (the cycle), and the game plays the first once
and repeats the second.
"""

from __future__ import annotations

import array
import wave
from pathlib import Path

import pytest

from alien_remake.audio import intro
from alien_remake.audio.intro import (
    CYCLE_JIFFIES,
    DEFAULT_PRG,
    LEAD_IN_JIFFIES,
    SPLICE_SEARCH_JIFFIES,
    SPLICE_WINDOW,
    IntroRender,
    _best_splice,
    loop_path,
    write_intro,
)

RATE = 8000
#: `$D416` copies ENV3 every jiffy `[C $9039]`; the envelope's 15-bit rate
#: counter phase is not part of the player's state, so this one register is
#: left out of the cycle comparison (DISC-372).
CUTOFF_HI = 0x16


@pytest.fixture(scope="module")
def written(tmp_path_factory: pytest.TempPathFactory) -> tuple[IntroRender, Path]:
    if not DEFAULT_PRG.exists():
        pytest.skip("extracted ALIEN.prg not present in out/")
    out = tmp_path_factory.mktemp("intro") / "intro.wav"
    return write_intro(DEFAULT_PRG, out, sample_rate=RATE), out


def _writes(render: IntroRender, start: int, length: int) -> list[tuple[int, int, int]]:
    return [
        (f - start, reg, val)
        for f, reg, val in render.sid_writes
        if start <= f < start + length and reg != CUTOFF_HI
    ]


def test_the_player_repeats_a_6120_jiffy_cycle_after_a_48_jiffy_lead_in(
    written: tuple[IntroRender, Path],
) -> None:
    render, _ = written
    first = _writes(render, LEAD_IN_JIFFIES, CYCLE_JIFFIES)
    second = _writes(render, LEAD_IN_JIFFIES + CYCLE_JIFFIES, CYCLE_JIFFIES)
    assert first and first == second
    # The old 6144-jiffy "sweep" is not the period, and the lead-in is not
    # part of the cycle.
    assert _writes(render, 0, 6144) != _writes(render, 6144, 6144)
    assert _writes(render, 0, CYCLE_JIFFIES) != first


def test_intro_wav_is_lead_in_plus_one_cycle_and_the_loop_file_one_cycle(
    written: tuple[IntroRender, Path],
) -> None:
    render, out = written
    per_jiffy = RATE / intro.JIFFY_HZ
    first = (LEAD_IN_JIFFIES + CYCLE_JIFFIES) * per_jiffy
    with wave.open(str(out)) as wav:
        assert first <= wav.getnframes() < first + SPLICE_SEARCH_JIFFIES * per_jiffy
    with wave.open(str(loop_path(out))) as wav:
        assert wav.getnframes() == CYCLE_JIFFIES * per_jiffy  # exactly 102 s
    # Together they are the first stretch of one continuous render: no seam
    # where intro.wav hands over to the loop.
    with wave.open(str(out)) as a, wave.open(str(loop_path(out))) as b:
        joined = a.readframes(a.getnframes()) + b.readframes(b.getnframes())
    assert joined == render.synth.pcm16()[: len(joined)]


def test_the_loop_file_ends_where_its_start_continues(
    written: tuple[IntroRender, Path],
) -> None:
    _, out = written
    with wave.open(str(loop_path(out))) as wav:
        pcm = array.array("h", wav.readframes(wav.getnframes()))
    steps = sorted(abs(pcm[i + 1] - pcm[i]) for i in range(len(pcm) - 1))
    # The wrap is no bigger a step than the waveform's own ordinary ones.
    assert abs(pcm[0] - pcm[-1]) <= steps[int(len(steps) * 0.99)]


def test_best_splice_finds_the_matching_point() -> None:
    period, at, w = 500, 240, SPLICE_WINDOW
    signal = [float((i * 7919) % 101) for i in range(1200)]
    for i in range(at - w, at + w):  # only around `at` does a period repeat
        signal[i + period] = signal[i]
    assert _best_splice(signal, 100, 300, period) == at


class _FakeMusic:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object]] = []

    def load(self, path: str) -> None:
        self.calls.append(("load", Path(path).name))

    def play(self, loops: int = 0) -> None:
        self.calls.append(("play", loops))

    def queue(self, path: str, loops: int = 0) -> None:
        self.calls.append(("queue", (Path(path).name, loops)))


def test_the_game_plays_intro_once_then_repeats_the_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pygame = pytest.importorskip("pygame")
    from alien_remake.render.pygame_app import PygameRenderer

    fake = _FakeMusic()
    monkeypatch.setattr(pygame.mixer, "music", fake)
    wav = tmp_path / "intro.wav"
    wav.write_bytes(b"")
    loop_path(wav).write_bytes(b"")
    PygameRenderer._start_intro_music(wav)
    assert fake.calls == [
        ("load", "intro.wav"),
        ("play", 0),
        ("queue", ("intro_loop.wav", -1)),
    ]


def test_an_intro_wav_without_a_loop_file_loops_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pygame = pytest.importorskip("pygame")
    from alien_remake.render.pygame_app import PygameRenderer

    fake = _FakeMusic()
    monkeypatch.setattr(pygame.mixer, "music", fake)
    wav = tmp_path / "intro.wav"
    wav.write_bytes(b"")
    PygameRenderer._start_intro_music(wav)
    assert fake.calls == [("load", "intro.wav"), ("play", -1)]
