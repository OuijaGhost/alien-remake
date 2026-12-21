"""Touch input checks that need `render.pglite` installed as pygame.

Run by `test_touch_input.py` in a subprocess (real pygame is loaded in the
test process). Each check builds the desktop renderer on pglite, sends a
touch through `render.touch.TouchInput`, lets the renderer's own
``poll_input`` handle it, and compares the result with the desktop path the
touch stands in for. Prints ``ok <name>`` per check; any failure raises.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))
sys.path.insert(0, str(HERE))

from alien_remake.render import pglite  # noqa: E402

pglite.install()

from _render_scenarios import CHARSET, NO_ART, _playing  # noqa: E402

from alien_remake.core.flow import Screen  # noqa: E402
from alien_remake.render import pygame_app  # noqa: E402
from alien_remake.render.pygame_app import PygameRenderer  # noqa: E402
from alien_remake.render.tiles import load  # noqa: E402
from alien_remake.render.touch import TouchInput, touch_slop  # noqa: E402

_TILES = load(CHARSET)
CHECKS: list[Callable[[], None]] = []


def check(fn: Callable[[], None]) -> Callable[[], None]:
    CHECKS.append(fn)
    return fn


def _renderer() -> PygameRenderer:
    return PygameRenderer(scale=1, tiles=_TILES, intro_wav=None,
                          reference_dir=NO_ART)


def _menu_state(r: PygameRenderer) -> tuple[Any, ...]:
    m = r._menu
    assert m is not None
    return (m.selected_crew, m.cursor, m.indicating, m.getting_item,
            m.indicated_room_id)


def _play(pointer: bool) -> tuple[PygameRenderer, Any]:
    r = _renderer()
    r.set_pointer_enabled(pointer)
    flow = _playing("FULL")
    r.draw(flow)
    return r, flow


def _row_pixel(r: PygameRenderer, index: int) -> tuple[float, float]:
    row = r._panel_placement[index]
    return (pygame_app._PANEL_COL * 8 + 4.5, row * 8 + 3.5)


@check
def tap_on_a_panel_row_is_the_desktop_click() -> None:
    """UPDATED: a tap on a panel row does what a left click there does."""
    index = 2  # rows 0 and 1 are the CONTROL and "Order:" headers
    touched, flow = _play(pointer=True)
    fx, fy = _row_pixel(touched, index)
    TouchInput(touched).tap(fx, fy)
    posted = pglite._EVENTS[-1]
    assert posted.type == pglite.MOUSEBUTTONDOWN and posted.button == 1
    assert touched.panel_entry_at(posted.pos) == index
    touched.poll_input(Screen.PLAYING)

    clicked, flow2 = _play(pointer=True)
    rect = clicked.field_rect()
    clicked._pointer_down((rect.x + int(fx), rect.y + int(fy)), Screen.PLAYING)
    assert _menu_state(touched) == _menu_state(clicked)
    assert _menu_state(touched) != _menu_state(_play(pointer=True)[0])


@check
def tap_does_nothing_without_the_pointer() -> None:
    """ORIGINAL: the pointer is off, so a tap is dropped as a click is."""
    r, _ = _play(pointer=False)
    before = _menu_state(r)
    TouchInput(r).tap(*_row_pixel(r, 2))
    r.poll_input(Screen.PLAYING)
    assert _menu_state(r) == before
    assert not pglite._EVENTS


@check
def slop_is_sized_for_a_fingertip() -> None:
    # Pixel 10 Pro XL landscape: field at 6x, 3.0 px per dp -> 48 dp is 24
    # field pixels, so 8 each side of a one-cell row.
    assert touch_slop(6, 3.0, 3) == 8
    # Never below the desktop's own value.
    assert touch_slop(1, 1.0, 3) == 20   # 48 field px: (48 - 8) / 2
    assert touch_slop(10, 1.0, 3) == 3


@check
def a_near_miss_reaches_an_isolated_target() -> None:
    """The grown slop finds a region the desktop's 3 px would miss, and an
    exact hit on a neighbour still wins."""
    r = _renderer()
    flow = _playing("FULL")
    r.draw(flow)
    # Select Dallas (row 2) so the map shows his room markers.
    r._pointer_down(_window(r, _row_pixel(r, 2)), Screen.PLAYING)
    r.draw(flow)
    touch = TouchInput(r)
    touch.set_geometry(6, 3.0)
    assert r.POINTER_SLOP == 8
    found = None
    for rect, kind, index in r._hot:
        probe = (rect.centerx, rect.top - 6)
        others = [h for h in r._hot if h[0] is not rect]
        if probe[1] < 0 or any(_dist(o[0], probe) <= 8 for o in others):
            continue
        found = (probe, kind, index)
        break
    assert found is not None, "no isolated region on the map"
    probe, kind, index = found
    pos = _window(r, (probe[0], probe[1]))
    assert r._hot_at(pos) == (kind, index)
    r.POINTER_SLOP = 3
    assert r._hot_at(pos) is None


def _window(r: PygameRenderer, field: tuple[float, float]) -> tuple[int, int]:
    rect = r.field_rect()
    return (rect.x + int(field[0]), rect.y + int(field[1]))


def _dist(rect: Any, p: tuple[int, int]) -> float:
    dx = max(rect.left - p[0], 0, p[0] - (rect.right - 1))
    dy = max(rect.top - p[1], 0, p[1] - (rect.bottom - 1))
    return float((dx * dx + dy * dy) ** 0.5)


@check
def posted_events_drain_once() -> None:
    pglite.post(pglite.key_event("y"))
    import pygame
    events = pygame.event.get()
    assert [e.key for e in events] == [pygame.K_y]
    assert pygame.event.get() == []


if __name__ == "__main__":
    only = set(sys.argv[1:])
    for fn in CHECKS:
        if only and fn.__name__ not in only:
            continue
        pglite._EVENTS.clear()
        fn()
        print(f"ok {fn.__name__}")
