"""The two CC0 interface sounds ship, and a player's own always win."""

from __future__ import annotations

import subprocess
import wave
from pathlib import Path

import pytest

from alien_remake import assets
from alien_remake.audio import samples, sfx

ROOT = Path(__file__).resolve().parent.parent


def _player(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> samples.SamplePlayer:
    monkeypatch.setattr(assets, "asset_roots", lambda: (tmp_path,))
    return samples.player()


def test_a_fresh_install_has_both_sounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = _player(tmp_path, monkeypatch)
    assert player.found() == [samples.CRT_WARMUP, samples.MENU_SELECT]
    assert len(player.variants(samples.MENU_SELECT)) == 2
    assert {row["author"] for row in player.credits()} == {"Sanderboah", "G.M_Isaac"}


def test_nothing_shipped_replaces_the_games_own_effects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    player = _player(tmp_path, monkeypatch)
    assert not [effect for effect in sfx.EFFECTS if player.available(effect)]


def test_a_supplied_cue_replaces_only_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    mine = tmp_path / samples.DIRECTORY / "menu_select.wav"
    mine.parent.mkdir()
    mine.write_bytes(b"RIFF")
    player = _player(tmp_path, monkeypatch)
    assert player.variants(samples.MENU_SELECT) == [mine]
    assert player.available(samples.CRT_WARMUP)
    assert [row["author"] for row in player.credits()] == ["Sanderboah"]


def test_shipped_sounds_raise_no_loudness_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("numpy")
    assert _player(tmp_path, monkeypatch).loudness_report() == []


def test_shipped_files_are_audible_and_in_the_phones_format() -> None:
    """The phone's mixer reads 16-bit only (`render/pglite_mixer.py`)."""
    clips = sorted(samples.BUNDLED.rglob("*.wav"))
    assert len(clips) == 3
    for clip in clips:
        with wave.open(str(clip), "rb") as w:
            assert (w.getsampwidth(), w.getframerate()) == (2, sfx.EXPORT_SAMPLE_RATE)
            assert any(w.readframes(w.getnframes())), f"{clip.name} is silent"


def test_git_does_not_ignore_the_shipped_sounds() -> None:
    """`*.wav` is ignored, which is how they went missing from the Deck."""
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    for clip in samples.BUNDLED.rglob("*.wav"):
        done = subprocess.run(["git", "check-ignore", "-q", str(clip)], cwd=ROOT)
        assert done.returncode == 1, f"{clip} would not be committed"
