"""Record a run pass by pass on the phone; replay it on the desktop.

**Box P5's gate.** The phone and the desktop must leave the same `GameState`
after every pass of the app loop, given the same input. The phone cannot be
stepped from outside, so it *records*: for each pass of
:func:`alien_remake.app.run_app`, the clock value the pass started on, the
events the renderer drained (the touches, already turned into clicks, keys
and joystick positions by :mod:`render.touch`), and a digest of the state the
pass left. :func:`replay` then gives the desktop renderer — real pygame, real
`pygame.event` queue — the same clicks and keys as real desktop events on the
same passes, with the same clock and the same simulation seed, and compares
the digest after every pass.

A trace is JSON lines: a header, then one object per pass. It holds inputs,
clock values and digests only — nothing from the disk.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import IO, TYPE_CHECKING, Any

from alien_remake.core.canon import digest
from alien_remake.core.flow import GameFlow, InputEvent, Screen

if TYPE_CHECKING:  # pragma: no cover
    from alien_remake.render.pygame_app import PygameRenderer

VERSION = 1


def state_digest(flow: GameFlow) -> str | None:
    """The digest of the running game's whole `GameState`, or None off-game."""
    return digest(flow.sim.state) if flow.sim is not None else None


def panel_state(renderer: PygameRenderer) -> list[Any] | None:
    """Where the CONTROL panel is: whose menu, which row, which mode.

    Not part of `GameState` (it is the player's place in the menu, held by
    the renderer's `MenuController`), but it decides what the next FIRE does,
    so the replay compares it too.
    """
    menu = renderer._menu
    if menu is None:
        return None
    return [menu.selected_crew, menu.cursor, menu.indicating,
            menu.getting_item, menu.indicated_room_id, menu.indicate_page]


# --------------------------------------------------------------------------
# Recording (on `render.pglite`)
# --------------------------------------------------------------------------

class Recorder:
    """Writes one line per pass. Used by the phone's backend.

    Call order within a pass, matching `run_app`: :meth:`clock` (the loop's
    ``now``), :meth:`polled` right after the renderer's ``poll_input``,
    :meth:`drawn` right after its ``draw``.
    """

    def __init__(self, out: IO[str], clock: Callable[[], float], *,
                 seed: int, options: dict[str, str]) -> None:
        self._out = out
        self._clock = clock
        self._header: dict[str, Any] | None = {
            "version": VERSION, "seed": seed, "options": dict(options),
        }
        self._last = 0.0
        self._t0: float | None = None
        self._inputs: dict[str, Any] = {}
        self.passes = 0

    def clock(self) -> float:
        self._last = self._clock()
        if self._t0 is None:
            self._t0 = self._last
        return self._last

    def polled(self, renderer: PygameRenderer,
               extra: Iterable[InputEvent] = ()) -> None:
        """Capture what the renderer's ``poll_input`` just read."""
        from alien_remake.render import pglite
        events: list[list[Any]] = []
        for event in pglite.last_drained:
            if event.type == pglite.MOUSEBUTTONDOWN:
                events.append(["click", event.pos[0], event.pos[1], event.button])
            elif event.type == pglite.KEYDOWN:
                events.append(["key", pglite.key_name(event.key), event.mod])
            elif event.type == pglite.JOYDEVICEADDED:
                events.append(["joy"])
            else:
                events.append(["other", event.type])
        stick = pglite._stick
        self._inputs = {
            "t": self._last,
            "ev": events,
            "hat": list(stick.seen_hat) if stick is not None else [0, 0],
            "btn": sorted(stick.seen_buttons) if stick is not None else [],
            "extra": [e.name for e in extra],
            # The pointer's reach this pass (the phone sets it once it knows
            # its screen, which can be after the first pass).
            "slop": renderer.POINTER_SLOP,
            # The window the positions above are in: the phone resizes it to
            # its whole screen once it knows its size.
            "win": list(renderer._window.get_size()),
        }

    def drawn(self, flow: GameFlow, renderer: PygameRenderer) -> None:
        """Write the pass: its inputs and the state it left."""
        if self._header is not None:
            self._header["t0"] = self._t0
            self._out.write(json.dumps(self._header) + "\n")
            self._header = None
        line = dict(self._inputs)
        line["screen"] = flow.screen.name
        line["state"] = state_digest(flow)
        line["panel"] = panel_state(renderer) if flow.sim is not None else None
        self._out.write(json.dumps(line, separators=(",", ":")) + "\n")
        self._out.flush()
        self.passes += 1


# --------------------------------------------------------------------------
# Replay (on real pygame)
# --------------------------------------------------------------------------

class _Pad:
    """The recorded joystick, standing in for a real pad on the desktop."""

    def __init__(self) -> None:
        self.hat = (0, 0)
        self.buttons: frozenset[int] = frozenset()

    def init(self) -> None: ...
    def get_name(self) -> str: return "replayed pad"
    def get_numhats(self) -> int: return 1
    def get_hat(self, _: int) -> tuple[int, int]: return self.hat
    def get_numaxes(self) -> int: return 0
    def get_axis(self, _: int) -> float: return 0.0
    def get_numbuttons(self) -> int: return 8
    def get_button(self, button: int) -> bool: return button in self.buttons


@dataclass
class ReplayResult:
    passes: int = 0
    game_passes: int = 0          #: passes with a game running (a state digest)
    mismatches: list[tuple[int, str, Any, Any]] = field(default_factory=list)
    screens: list[str] = field(default_factory=list)   #: in order of first visit

    @property
    def ok(self) -> bool:
        return self.passes > 0 and not self.mismatches


class _ReplayBackend:
    """`AppRenderer` for `run_app`: the real renderer, fed the recorded passes."""

    def __init__(self, renderer: PygameRenderer, header: dict[str, Any],
                 passes: list[dict[str, Any]], result: ReplayResult) -> None:
        self._renderer = renderer
        self._passes = passes
        self._t0 = float(header["t0"])
        self._i = 0
        self._started = False
        self._result = result
        self._pad = _Pad()
        renderer._joystick = self._pad  # type: ignore[assignment]

    def now(self) -> float:
        if not self._started:
            return self._t0
        return float(self._passes[min(self._i, len(self._passes) - 1)]["t"])

    def poll_input(self, screen: Screen) -> list[InputEvent]:
        import pygame
        rec = self._passes[self._i]
        win = rec.get("win")
        if win is not None and tuple(win) != self._renderer._window.get_size():
            # First, as SDL would deliver it: the clicks below are positions
            # in the resized window.
            pygame.event.post(pygame.event.Event(
                pygame.VIDEORESIZE, w=win[0], h=win[1], size=tuple(win)))
        for ev in rec["ev"]:
            if ev[0] == "click":
                pygame.event.post(pygame.event.Event(
                    pygame.MOUSEBUTTONDOWN, pos=(ev[1], ev[2]), button=ev[3]))
            elif ev[0] == "key":
                pygame.event.post(pygame.event.Event(
                    pygame.KEYDOWN, key=getattr(pygame, f"K_{ev[1]}"),
                    mod=ev[2], unicode="", scancode=0))
        self._pad.hat = (rec["hat"][0], rec["hat"][1])
        self._pad.buttons = frozenset(rec["btn"])
        self._renderer.POINTER_SLOP = int(rec["slop"])
        events = list(self._renderer.poll_input(screen))
        return events + [InputEvent[name] for name in rec["extra"]]

    def poll_orders(self) -> list[Any]:
        return self._renderer.poll_orders()

    def poll_special_options(self) -> list[Any]:
        return self._renderer.poll_special_options()

    def poll_skip_turn(self) -> bool:
        return self._renderer.poll_skip_turn()

    def select_crew(self, crew_id: str) -> None:
        self._renderer.select_crew(crew_id)

    def play_sound_cues(self, state: Any) -> Any:
        return self._renderer.play_sound_cues(state)

    def draw(self, flow: GameFlow) -> None:
        self._renderer.draw(flow)
        rec = self._passes[self._i]
        result = self._result
        got_state = state_digest(flow)
        if flow.screen.name != rec["screen"]:
            result.mismatches.append(
                (self._i, "screen", rec["screen"], flow.screen.name))
        elif got_state != rec["state"]:
            result.mismatches.append((self._i, "state", rec["state"], got_state))
        else:
            panel = panel_state(self._renderer) if flow.sim is not None else None
            if panel != rec["panel"]:
                result.mismatches.append((self._i, "panel", rec["panel"], panel))
        if not result.screens or result.screens[-1] != flow.screen.name:
            result.screens.append(flow.screen.name)
        result.passes += 1
        result.game_passes += got_state is not None
        self._i += 1

    def should_quit(self) -> bool:
        # Stop at the end of the trace, and at the first divergence: after it
        # every later pass differs and says nothing new.
        return self._i >= len(self._passes) or bool(self._result.mismatches)

    def close(self) -> None: ...

    def start(self) -> None:
        self._started = True


def read(lines: Iterable[str]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """A trace's header and passes."""
    rows = [json.loads(line) for line in lines if line.strip()]
    if not rows or rows[0].get("version") != VERSION:
        raise ValueError("not a trace this version reads")
    return rows[0], rows[1:]


def replay(lines: Iterable[str], renderer: PygameRenderer) -> ReplayResult:
    """Run the recorded passes on ``renderer`` (the desktop's, on real
    pygame, at scale 1 as the phone's is) and compare every pass."""
    from alien_remake.app import run_app
    from alien_remake.session import build_flow

    header, passes = read(lines)
    result = ReplayResult()
    if not passes:
        return result
    flow = build_flow(renderer, dict(header["options"]), seed=header["seed"])
    backend = _ReplayBackend(renderer, header, passes, result)

    def now() -> float:
        return backend.now()

    # `run_app` reads the clock once before its loop (`last_tick`): the
    # recorder's very first reading. Every later reading is a pass's own.
    first = True

    def clock() -> float:
        nonlocal first
        if first:
            first = False
            value = now()
            backend.start()
            return value
        return now()

    run_app(flow, backend, frame_hz=30.0, now=clock, sleep=lambda _s: None)  # type: ignore[arg-type]
    return result
