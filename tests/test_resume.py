"""Box L2: a saved game comes back exactly, and goes on exactly.

The phone saves when it leaves the foreground and restores on launch
(`alien_remake.resume`). Here a game is played, saved, restored into a
freshly built flow and renderer (as a new process would build them), and
then both the original and the restored game are played on with the same
input: state, simulation internals and panel must agree at every step.
"""

from __future__ import annotations

import os
import pickle
from pathlib import Path
from typing import Any

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")

import pygame
import pytest

from alien_remake import resume
from alien_remake.core.canon import digest
from alien_remake.core.flow import GameFlow, GameMode, Screen
from alien_remake.render.pygame_app import PygameRenderer
from alien_remake.render.tiles import load
from alien_remake.render.trace import panel_state
from alien_remake.session import build_flow

ROOT = Path(__file__).resolve().parents[1]
CHARSET = ROOT / "out" / "charset.bin"

pytestmark = pytest.mark.skipif(
    not CHARSET.exists(),
    reason="needs out/charset.bin (decoded from the user's disk)",
)


def _game(profile: str, *, turns: bool = False) -> tuple[GameFlow, PygameRenderer]:
    renderer = PygameRenderer(scale=1, tiles=load(CHARSET), intro_wav=None,
                              reference_dir=ROOT / "does-not-exist")
    model = GameFlow().options
    model.apply_profile(profile)
    values = dict(model.values)
    if turns:
        values["turns"] = "on"
    return build_flow(renderer, values, seed=77), renderer


def _keys(step: int) -> list[int]:
    """A fixed script of panel keys, by step number."""
    cycle = step % 90
    if cycle in (5, 9, 13, 40, 44):
        return [pygame.K_DOWN]
    if cycle in (20, 50, 70):
        return [pygame.K_SPACE]
    if cycle == 80:
        return [pygame.K_LEFT]
    return []


def _step(flow: GameFlow, renderer: PygameRenderer, step: int) -> None:
    for key in _keys(step):
        renderer._handle_play_key(key)
    assert flow.sim is not None
    flow.sim.advance()
    flow.sim.state.sound_cues.clear()
    flow.sync_phase()
    renderer.draw(flow)


def _fingerprint(flow: GameFlow, renderer: PygameRenderer) -> tuple[Any, ...]:
    sim = flow.sim
    assert sim is not None
    return (
        flow.screen, digest(sim.state), sim.rng.getstate(),
        digest([list(sim._orders), sim._jones_timer, sim._jones_next]),
        panel_state(renderer), flow.turn_order, flow.turn_actor_index,
        flow.turn_actions_left, flow.turn_count,
    )


@pytest.mark.parametrize("profile,turns", [
    ("original", False), ("updated", False), ("updated", True),
])
def test_a_saved_game_resumes_and_continues_identically(
    tmp_path: Path, profile: str, turns: bool,
) -> None:
    flow, renderer = _game(profile, turns=turns)
    flow._start(GameMode.FULL)
    flow.screen = Screen.PLAYING
    renderer.draw(flow)
    for step in range(400):
        _step(flow, renderer, step)
        if flow.screen is not Screen.PLAYING:
            break
    assert panel_state(renderer) is not None

    path = tmp_path / "data" / "resume.bin"
    assert resume.save(path, flow, renderer) is True

    # A new process: nothing shared with the game above.
    flow2, renderer2 = _game(profile, turns=turns)
    data = resume.load(path)
    assert data is not None
    resume.restore(data, flow2, renderer2)
    assert flow2.sim is not flow.sim
    assert _fingerprint(flow2, renderer2) == _fingerprint(flow, renderer)

    renderer2.draw(flow2)
    for step in range(400, 900):
        if flow.screen is not Screen.PLAYING:
            break
        _step(flow, renderer, step)
        _step(flow2, renderer2, step)
        assert _fingerprint(flow2, renderer2) == _fingerprint(flow, renderer), step
    renderer.close()
    renderer2.close()


def test_nothing_is_kept_when_no_game_is_running(tmp_path: Path) -> None:
    flow, renderer = _game("updated")
    path = tmp_path / "resume.bin"
    flow._start(GameMode.FULL)
    flow.screen = Screen.PLAYING
    assert resume.save(path, flow, renderer) and path.exists()
    flow.abandon()                                   # back to the front end
    assert flow.sim is None or flow.screen is not Screen.PLAYING
    assert resume.save(path, flow, renderer) is False
    assert not path.exists() and resume.load(path) is None
    renderer.close()


def test_an_unreadable_or_older_save_is_dropped(tmp_path: Path) -> None:
    path = tmp_path / "resume.bin"
    path.write_bytes(b"not a save")
    assert resume.load(path) is None and not path.exists()
    path.write_bytes(pickle.dumps({"version": resume.VERSION + 1}))
    assert resume.load(path) is None and not path.exists()


def test_a_game_saved_on_its_ending_comes_back_on_its_ending(tmp_path: Path) -> None:
    flow, renderer = _game("updated")
    flow._start(GameMode.FULL)
    assert flow.sim is not None
    flow.sim.state.ship_destroyed = True
    flow.screen = Screen.ENDED
    path = tmp_path / "resume.bin"
    assert resume.save(path, flow, renderer)
    flow2, renderer2 = _game("updated")
    data = resume.load(path)
    assert data is not None
    resume.restore(data, flow2, renderer2)
    assert flow2.screen is Screen.ENDED
    assert flow2.sim is not None
    assert digest(flow2.sim.state) == digest(flow.sim.state)
    renderer2.draw(flow2)
    renderer.close()
    renderer2.close()
