"""Save a running game and bring it back exactly (the phone's box L2).

Android may kill an app once it is in the background, without asking. The
phone saves the running game every time it leaves the foreground and, when
the app is started again, restores it: the same `GameState`, the same
simulation internals (its random generator, queued orders, timers), the same
turn bookkeeping and the same place in the CONTROL panel, so play continues
as if nothing happened.

The whole `Simulation` is pickled, not a chosen subset: anything left out
would be a way for the resumed game to differ. The file is the app's own,
written to its private storage and read back only by it; it is never a
format for exchanging games.

There is nothing to save off-game (the front end restarts from the top), so
saving with no game running removes the file.
"""

from __future__ import annotations

import os
import pickle
from pathlib import Path
from typing import TYPE_CHECKING, Any

from alien_remake.core.flow import GameFlow, Screen
from alien_remake.core.menu import MenuController

if TYPE_CHECKING:  # pragma: no cover
    from alien_remake.render.pygame_app import PygameRenderer

VERSION = 1

#: `GameFlow`'s per-game fields (everything `_start` sets or play changes).
_FLOW_FIELDS = (
    "_chosen_mode", "death_variant", "turn_count", "turn_order",
    "turn_actor_index", "turn_actions_left", "_screen_ticks",
)
#: `MenuController`'s own state: where the player is in the panel.
_MENU_FIELDS = (
    "_selected_crew", "cursor", "indicating", "getting_item",
    "indicated_room_id", "indicate_page", "_root_cursor", "view_epoch",
    "view_epoch_strength", "turns_on", "skip_turn_requested",
)
#: Screens a game can be saved on (the ones that have a simulation).
_GAME_SCREENS = frozenset({
    Screen.OPENING, Screen.INTRO_PROMPT, Screen.INTRO_LEGEND, Screen.PLAYING,
    Screen.ENDED,
})


def save(path: Path, flow: GameFlow, renderer: PygameRenderer) -> bool:
    """Write the running game to ``path``; True if there was one to write.

    With no game running the file is removed. The write is atomic (a
    temporary file, then a rename), so a kill mid-save leaves the previous
    save, never half of one.
    """
    path = Path(path)
    if flow.sim is None or flow.screen not in _GAME_SCREENS:
        clear(path)
        return False
    menu = renderer._menu if renderer._sim is flow.sim else None
    data = {
        "version": VERSION,
        "screen": flow.screen.name,
        "flow": {name: getattr(flow, name) for name in _FLOW_FIELDS},
        "sim": flow.sim,
        "menu": (None if menu is None
                 else {name: getattr(menu, name) for name in _MENU_FIELDS}),
        "attacking": renderer._attacking,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "wb") as handle:
        pickle.dump(data, handle, protocol=pickle.HIGHEST_PROTOCOL)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    return True


def clear(path: Path) -> None:
    try:
        Path(path).unlink()
    except FileNotFoundError:
        pass


def load(path: Path) -> dict[str, Any] | None:
    """The saved game, or None if there is none or it cannot be read (an
    unreadable or older-version save is dropped: the game starts fresh)."""
    path = Path(path)
    try:
        with open(path, "rb") as handle:
            data = pickle.load(handle)
    except FileNotFoundError:
        return None
    except Exception:
        clear(path)
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION:
        clear(path)
        return None
    return data


def restore(data: dict[str, Any], flow: GameFlow,
            renderer: PygameRenderer) -> None:
    """Put a loaded game into a freshly built ``flow`` and ``renderer``."""
    for name, value in data["flow"].items():
        setattr(flow, name, value)
    flow.sim = data["sim"]
    flow.screen = Screen[data["screen"]]
    # The renderer adopts a simulation on its first play frame and builds a
    # fresh panel for it; do that now, so the panel can be put back where the
    # player left it.
    sim = data["sim"]
    renderer._sim = sim
    renderer._ship = sim.ship
    # A new controller starts with nobody selected and writes that into the
    # state (`selected_crew`'s setter); the saved state must not lose its own.
    selected = sim.state.selected_crew_id
    menu = MenuController(sim)
    sim.state.selected_crew_id = selected
    menu.on_action = renderer._on_menu_action
    if data["menu"] is not None:
        for name, value in data["menu"].items():
            setattr(menu, name, value)
    renderer._menu = menu
    renderer._attacking = data["attacking"]
