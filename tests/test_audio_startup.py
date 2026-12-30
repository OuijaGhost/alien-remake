"""The title music survives a first run, and a bad audio device is not fatal."""

from __future__ import annotations

from pathlib import Path

import pytest

pygame = pytest.importorskip("pygame")

from alien_remake.core.flow import Screen                 # noqa: E402
from alien_remake.render import audio, pygame_app         # noqa: E402


def test_the_intro_is_found_when_it_appears_after_import(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first-run disk picker writes `intro.wav` once the module is loaded."""
    monkeypatch.setenv("ALIEN_REMAKE_ASSETS", str(tmp_path))
    tune = tmp_path / "intro.wav"
    tune.write_bytes(b"")
    renderer = pygame_app.PygameRenderer()
    try:
        assert renderer._intro_wav == tune
    finally:
        renderer.close()


def test_an_explicit_none_still_means_no_intro() -> None:
    renderer = pygame_app.PygameRenderer(intro_wav=None)
    try:
        assert renderer._intro_wav is None
    finally:
        renderer.close()


def test_a_refused_layout_falls_back_to_the_default_mixer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    def init(**kwargs: object) -> None:
        calls.append(kwargs)
        assert len(calls) < 5, "init_mixer is calling itself"
        if kwargs:
            raise pygame.error("layout refused")

    monkeypatch.setattr(pygame.mixer, "get_init", lambda: None)
    monkeypatch.setattr(pygame.mixer, "init", init)
    audio.init_mixer()
    assert len(calls) == 2 and calls[1] == {}


def test_no_audio_device_is_silence_reported_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise pygame.error("no audio device")

    tune = tmp_path / "intro.wav"
    tune.write_bytes(b"")
    renderer = pygame_app.PygameRenderer(intro_wav=tune)
    try:
        monkeypatch.setattr(pygame.mixer, "get_init", lambda: None)
        monkeypatch.setattr(pygame.mixer, "init", refuse)
        monkeypatch.setattr(pygame.mixer.music, "load", refuse)
        capsys.readouterr()
        for _ in range(3):
            renderer._update_intro_music(Screen.TITLE)
        assert capsys.readouterr().out.count("intro music skipped") == 1
    finally:
        monkeypatch.undo()
        renderer.close()
