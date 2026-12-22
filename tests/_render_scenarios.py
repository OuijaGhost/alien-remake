"""Every screen, drawn by the real renderer, as a list of named frames.

Shared by `test_pglite_parity.py`: it runs `capture()` once with real pygame
and once in a subprocess with `render.pglite` installed as pygame, and the two
must be pixel-identical. Run as a script (``python _render_scenarios.py OUT``)
it installs pglite first and writes the frames to ``OUT`` (an .npz).

Each scenario starts from a fresh `GameFlow` on one screen and advances it
the way the app loop does (tick, then draw), keeping chosen frames. Nothing
here is random or clock-driven, so both runs see the same sequence.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Any, Callable, Iterator

CHARSET = Path("out") / "charset.bin"
#: The play screen's map needs the ship data the desktop loads from here; a
#: missing directory simply means no supplied art on either side.
NO_ART = Path("does-not-exist")

Frame = tuple[str, Any, tuple[int, int, int]]


def _flow(screen: Any, **kw: Any) -> Any:
    from alien_remake.core.flow import GameFlow
    flow = GameFlow(**kw)
    flow.screen = screen
    flow._screen_ticks = 0
    return flow


def _seeded_sim(mode: Any, death_variant: Any) -> Any:
    """`default_simulation`, but on a fixed rng: the FULL game rolls its first
    victim in the constructor from the simulation's own `random.Random()`."""
    from alien_remake.core.sim import Simulation
    sim = Simulation(mode=mode, death_variant=death_variant,
                     rng=random.Random(1984))
    sim.state.awake_crew = sum(
        1 for c in sim.state.crew.values() if c.alive and c.awake
    )
    return sim


def _started(mode_name: str = "FULL", **kw: Any) -> Any:
    from alien_remake.core.flow import GameFlow, GameMode
    flow = GameFlow(sim_factory=_seeded_sim, **kw)
    flow._start(getattr(GameMode, mode_name))
    return flow


def scenarios() -> list[tuple[str, Callable[[], Any], list[int]]]:
    """(name, flow factory, frame numbers to keep), in a fixed order."""
    from alien_remake.core.flow import Screen
    from alien_remake.core.modes import FrontEnd
    S = Screen
    classic = {"front_end": FrontEnd.CLASSIC}
    out: list[tuple[str, Callable[[], Any], list[int]]] = [
        # R1: boot and front-end cards
        ("first_run", lambda: _flow(S.FIRST_RUN, ask_edition=True), [1, 30]),
        ("boot", lambda: _flow(S.BOOT, show_boot=True), [1, 30]),
        ("loading_menu", lambda: _flow(S.LOADING_MENU, **classic), [1, 20, 60, 120]),
        ("notice", lambda: _flow(S.NOTICE, **classic), [1, 30]),
        ("welcome", lambda: _flow(S.WELCOME, **classic), [1, 10, 40, 90, 200]),
        ("loading_play", lambda: _flow(S.LOADING_PLAY, **classic), [1, 30]),
        # R2: instructions, introduction, manual, options, credits, advert
        ("instructions", lambda: _flow(S.INSTRUCTIONS, **classic), [1, 30]),
        ("instruction_pages", lambda: _flow(S.INSTRUCTION_PAGES, **classic), [1, 30]),
        ("intro_prompt", lambda: _started("SHORT"), [1, 30]),
        ("intro_legend", lambda: _legend(), [1, 30, 120, 400]),
        ("manual", lambda: _flow(S.MANUAL), [1, 30]),
        ("options", lambda: _flow(S.OPTIONS), [1, 30]),
        ("credits", lambda: _flow(S.CREDITS), [1, 30]),
        ("exit_advert", lambda: _flow(S.EXIT_ADVERT), [1, 30, 120]),
        # title (the proof's screen, kept as a regression)
        ("title", lambda: _flow(S.TITLE), [1, 60, 200, 400]),
        # R3: selection and the opening notice
        ("game_selection", lambda: _flow(S.GAME_SELECTION), [1, 30, 120]),
        ("opening", lambda: _started("FULL"), [1, 30, 90]),
        # R4/R5: the play screen
        ("playing_full", lambda: _playing("FULL"), [1, 2, 30, 90]),
        ("playing_short", lambda: _playing("SHORT"), [1, 30]),
        # R4/R5 again, live: the game advancing every frame as the app loop
        # does (Alien, Jones, notices, sound-cue driven sequences)
        ("played_full", lambda: _playing("FULL"), [10, 60, 150, 300, 600]),
        # R6: every ending
        ("ended_returns", lambda: _ended(), [1, 30]),
        ("ended_alien_dead_launch", lambda: _ended(destruct=True,
                                                   alien_dead=True,
                                                   launched=True), [1]),
        ("ended_all_lost", lambda: _ended(destruct=True, all_lost=True), [1]),
        ("ended_breach", lambda: _ended(destruct=True, destroyed=True),
         [1, 20, 60, 120, 200, 400]),
        # R8: the same screens under the ORIGINAL preset (DEC-044): no
        # pointer, the full loader chain, the ROM's own rules
        ("orig_welcome", lambda: _original(_flow(S.WELCOME, **classic)), [1, 90]),
        ("orig_title", lambda: _original(_flow(S.TITLE, **classic)), [1, 200]),
        ("orig_selection", lambda: _original(_flow(S.GAME_SELECTION, **classic)), [1, 30]),
        ("orig_opening", lambda: _original(_started("FULL", **classic)), [1, 30]),
        ("orig_played", lambda: _original(_playing("FULL", **classic)), [10, 150, 600]),
        ("orig_played_short", lambda: _original(_playing("SHORT", **classic)), [10, 300]),
        ("orig_ended", lambda: _original(_ended(destruct=True, alien_dead=True)), [1]),
        # R7: the one screen effect the field carries (BOOT, `screen_fx` on)
        ("boot_fx", lambda: _boot_fx(), [1, 5, 15, 40, 90, 200]),
    ]
    return out


def _legend() -> Any:
    from alien_remake.core.flow import Screen
    flow = _started("SHORT")
    flow.screen = Screen.INTRO_LEGEND
    return flow


def _original(flow: Any) -> Any:
    flow.options.apply_profile("original")
    return flow


def _playing(mode: str, **kw: Any) -> Any:
    from alien_remake.core.flow import Screen
    flow = _started(mode, **kw)
    flow.screen = Screen.PLAYING
    return flow


def _ended(*, destruct: bool = False, alien_dead: bool = False,
           launched: bool = False, all_lost: bool = False,
           destroyed: bool = False) -> Any:
    from alien_remake.core import constants
    from alien_remake.core.flow import Screen
    flow = _started("FULL")
    state = flow.sim.state
    state.ship_destructing = destruct
    state.ship_destroyed = destroyed
    state.narcissus_launched = launched
    if alien_dead and state.alien is not None:
        state.alien.damage = constants.ALIEN_DAMAGE_TO_KILL
    if all_lost:
        for c in state.crew.values():
            c.alive = False
            c.health = 0
    flow.screen = Screen.ENDED
    return flow


def _boot_fx() -> Any:
    from alien_remake.core.flow import Screen
    flow = _flow(Screen.BOOT, show_boot=True)
    flow.options.values["screen_fx"] = "on"
    return flow


def _step(flow: Any, renderer: Any) -> None:
    """One frame of the app loop's game advance (`app.run_app`)."""
    from alien_remake.core.flow import Screen
    if flow.screen is Screen.PLAYING and flow.sim is not None:
        flow.sim.advance()
        renderer.play_sound_cues(flow.sim.state)
        flow.sim.state.sound_cues.clear()
        flow.sync_phase()
    elif flow.screen is Screen.ENDED:
        flow._screen_ticks += 1
    else:
        flow.tick()


def _border(renderer: Any) -> tuple[int, int, int]:
    return tuple(int(v) for v in renderer._last_border)  # type: ignore[return-value]


#: The phone's whole screen at C64 resolution (a Pixel at 2404x1080 with the
#: field at 5x): the window the phone gives the renderer, border included.
PHONE_WINDOW = (481, 216)


def window_scenarios() -> list[tuple[str, Callable[[], Any], list[int], str]]:
    """(name, flow factory, frames to keep, CRT preset): the *window* as the
    renderer presents it at the phone's size - border, field, and the CRT
    chain when it is on."""
    from alien_remake.core.flow import Screen
    return [
        ("win_play_off", lambda: _playing("FULL"), [1, 12], "off"),
        ("win_play_subtle", lambda: _playing("FULL"), [1, 2, 12, 40], "subtle"),
        ("win_play_full", lambda: _playing("FULL"), [1, 12], "full"),
        ("win_selection_subtle", lambda: _flow(Screen.GAME_SELECTION), [1, 9], "subtle"),
        ("win_title_full", lambda: _flow(Screen.TITLE), [1, 60], "full"),
        ("win_ended_subtle", lambda: _ended(destroyed=True), [1, 20], "subtle"),
    ]


def capture(only: list[str] | None = None) -> Iterator[Frame]:
    """Yield (name, rgb[h, w, 3] uint8, border) for every kept frame."""
    import numpy as np
    import pygame

    from alien_remake.render.pygame_app import PygameRenderer
    from alien_remake.render.tiles import load

    tiles = load(CHARSET)
    for name, make, keep in scenarios():
        if only and name not in only:
            continue
        r = PygameRenderer(scale=1, tiles=tiles, intro_wav=None,
                           reference_dir=NO_ART)
        try:
            # The FULL game rolls who dies first and where the Alien starts
            # from `random`; both runs must roll the same.
            random.seed(1984)
            flow = make()
            for frame in range(1, max(keep) + 1):
                if frame > 1:
                    _step(flow, r)
                r.draw(flow)
                if frame in keep:
                    rgb = np.asarray(
                        pygame.surfarray.array3d(r._surface)
                    ).transpose(1, 0, 2).copy()
                    yield (f"{name}@{frame}:{flow.screen.name}", rgb, _border(r))
        finally:
            r.close()
    from alien_remake.render.crt import preset
    for name, make, keep, crt_name in window_scenarios():
        if only and name not in only:
            continue
        r = PygameRenderer(scale=1, tiles=tiles, intro_wav=None,
                           reference_dir=NO_ART)
        try:
            # What the renderer's own VIDEORESIZE handler does.
            r._windowed_size = PHONE_WINDOW
            r._window = pygame.display.set_mode(PHONE_WINDOW, pygame.RESIZABLE)
            r.set_crt(preset(crt_name))
            # The tube runs on the wall clock; here it steps one frame a
            # draw, so both runs see the same tube.
            r._advance_tube = (  # type: ignore[method-assign]
                lambda r=r: r._crt.advance(1 / 30) if r._crt is not None else None
            )
            random.seed(1984)
            flow = make()
            for frame in range(1, max(keep) + 1):
                if frame > 1:
                    _step(flow, r)
                r.draw(flow)
                if frame in keep:
                    rgb = np.asarray(
                        pygame.surfarray.array3d(r._window)
                    ).transpose(1, 0, 2).copy()
                    assert rgb.shape == (PHONE_WINDOW[1], PHONE_WINDOW[0], 3)
                    yield (f"{name}@{frame}:{flow.screen.name}", rgb, _border(r))
        finally:
            r.close()


def main(out: str, only: list[str]) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from alien_remake.render import pglite
    pglite.install()
    import numpy as np
    arrays: dict[str, Any] = {}
    for name, rgb, border in capture(only or None):
        arrays[name] = rgb
        arrays["border:" + name] = np.array(border, dtype=np.uint8)
    np.savez_compressed(out, **arrays)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
