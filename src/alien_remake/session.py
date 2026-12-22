"""A `GameFlow` wired to a renderer the way the desktop's ``main`` wires it.

Shared by the phone (`android/.../alien_android.py`) and the trace replay
(`render/trace.py`), so both build their games from the options screen's
values through the same `apply_rules`, and a saved options change reaches the
renderer and the next game the same way.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from typing import TYPE_CHECKING

from alien_remake.__main__ import _LiveRules, apply_rules
from alien_remake.core import options as options_module
from alien_remake.core.flow import GameFlow, default_simulation
from alien_remake.core.modes import (
    AlienStart, AndroidVariant, DeathVariant, FrontEnd, GameMode, JonesCatch,
)

if TYPE_CHECKING:  # pragma: no cover
    from alien_remake.core.sim import Simulation
    from alien_remake.render.pygame_app import PygameRenderer


def _front_end(values: dict[str, str]) -> FrontEnd:
    return FrontEnd.CLASSIC if values.get("front_end") == "classic" else FrontEnd.QUICK


def _present(renderer: PygameRenderer, values: dict[str, str]) -> None:
    """The options that are presentation, not rules: the CRT look and the two
    audio rows, applied as the desktop's `main` applies them."""
    from alien_remake.render.crt import preset
    renderer.set_crt(preset(values.get("crt", "off")))
    renderer.set_audio(values.get("sound", "game"),
                       values.get("game_audio", "original"))


def build_flow(
    renderer: PygameRenderer,
    current: dict[str, str],
    *,
    first_run: bool = False,
    save: Callable[[dict[str, str]], None] | None = None,
    seed: int | None = None,
) -> GameFlow:
    """A flow started from ``current`` (the options screen's values).

    ``save`` is called with the values whenever the options screen commits a
    change (the desktop writes its settings file there). ``seed`` makes every
    game's simulation repeatable: each new game gets ``random.Random(seed)``.
    """
    front = _front_end(current)
    flow = GameFlow(front_end=front, ask_edition=first_run,
                    current_options=current)
    renderer.set_front_end(front)
    renderer.set_pointer_enabled(options_module.pointer_allowed(current))
    _present(renderer, current)
    live = _LiveRules(
        alien_start=AlienStart.ORIGINAL, jones=JonesCatch.PATIENT,
        death=DeathVariant.ORIGINAL, android=AndroidVariant.ORIGINAL,
        weapon_breach_gates=False,
    )
    apply_rules(live, flow.options.values)  # every field, from the values

    def make_sim(mode: GameMode, _dv: DeathVariant) -> Simulation:
        return default_simulation(
            mode, live.death, live.alien_start, live.jones, live.android,
            live.weapon_breach_gates,
            rng=None if seed is None else random.Random(seed),
        )

    def options_saved(values: dict[str, str]) -> None:
        apply_rules(live, values)
        chosen = _front_end(values)
        flow.set_front_end(chosen)
        renderer.set_front_end(chosen)
        renderer.set_pointer_enabled(options_module.pointer_allowed(values))
        _present(renderer, values)
        if save is not None:
            save(values)

    flow._sim_factory = make_sim
    flow.on_options_saved = options_saved
    return flow
