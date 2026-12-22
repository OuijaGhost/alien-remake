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
def a_held_stick_repeats_at_the_desktop_rate() -> None:
    """P3: the stick is a joystick to the renderer, so a held direction
    steps the panel cursor once on the push and then at JOY_REPEAT_HZ."""
    from alien_remake.core import constants
    r, _ = _play(pointer=False)          # ORIGINAL: the stick carries play
    touch = TouchInput(r)
    r.poll_input(Screen.PLAYING)         # the hot-plug is seen here
    assert r._joystick is not None
    moves: list[int] = []
    assert r._menu is not None
    r._menu.move = lambda d: moves.append(d)  # type: ignore[method-assign]
    touch.stick(0, 1)
    frames = 300                          # 10 s of the 30 Hz loop
    for _n in range(frames):
        r.poll_input(Screen.PLAYING)
    assert set(moves) == {1}
    expected = constants.JOY_REPEAT_HZ * frames / 30.0
    assert abs(len(moves) - expected) <= 1.0, (len(moves), expected)
    touch.stick(0, 0)
    before = len(moves)
    for _n in range(30):
        r.poll_input(Screen.PLAYING)
    assert len(moves) == before
    touch.stick(0, -1)
    r.poll_input(Screen.PLAYING)
    assert moves[-1] == -1               # no delay before the first step


@check
def the_stick_sends_menu_directions_off_the_play_screen() -> None:
    from alien_remake.core.flow import InputEvent
    r = _renderer()
    touch = TouchInput(r)
    r.poll_input(Screen.OPTIONS)
    for (dx, dy), want in (((0, -1), [InputEvent.UP]),
                           ((0, 1), [InputEvent.DOWN]),
                           ((-1, 0), [InputEvent.LEFT]),
                           ((1, 0), [InputEvent.RIGHT]),
                           ((1, -1), [InputEvent.UP, InputEvent.RIGHT])):
        touch.stick(dx, dy)
        assert r.poll_input(Screen.OPTIONS) == want, (dx, dy)
        touch.stick(0, 0)
        assert r.poll_input(Screen.OPTIONS) == []


@check
def fire_is_the_desktops_space_key() -> None:
    import pygame
    from alien_remake.core.flow import InputEvent
    r = _renderer()
    touch = TouchInput(r)
    r.poll_input(Screen.OPTIONS)
    touch.fire()
    assert r.poll_input(Screen.OPTIONS) == [InputEvent.FIRE]
    assert r.poll_input(Screen.OPTIONS) == []
    # In play: the same panel state as the desktop's Space.
    fired, _ = _play(pointer=False)
    t2 = TouchInput(fired)
    for _n in range(2):
        fired._handle_play_key(pygame.K_DOWN)
    t2.fire()
    fired.poll_input(Screen.PLAYING)
    keyed, _ = _play(pointer=False)
    for _n in range(2):
        keyed._handle_play_key(pygame.K_DOWN)
    keyed._handle_play_key(pygame.K_SPACE)
    assert _menu_state(fired) == _menu_state(keyed)
    assert _menu_state(fired) != _menu_state(_play(pointer=False)[0])


@check
def back_is_the_desktops_escape() -> None:
    from alien_remake.core.flow import InputEvent
    r = _renderer()
    touch = TouchInput(r)
    r.poll_input(Screen.OPTIONS)
    touch.back()
    assert r.poll_input(Screen.OPTIONS) == [InputEvent.ABANDON]
    # In play it backs out of a crew menu, as the panel's own back row does.
    p, _ = _play(pointer=True)
    tp = TouchInput(p)
    p._pointer_down(_window(p, _row_pixel(p, 2)), Screen.PLAYING)
    assert _menu_state(p)[0] == "dallas"
    tp.back()
    assert p.poll_input(Screen.PLAYING) == []
    assert _menu_state(p)[0] is None


@check
def the_strip_lists_what_each_screen_reads() -> None:
    """P4: every strip key is accepted by the flow on its screen (the screen
    changes or the flow's state does), and nothing else is offered."""
    from _render_scenarios import _flow, _original, _started
    from alien_remake.core.modes import FrontEnd
    r = _renderer()
    touch = TouchInput(r)
    classic = {"front_end": FrontEnd.CLASSIC}
    assert touch.strip_keys(_flow(Screen.WELCOME, **classic)) == "1Q"
    assert touch.strip_keys(_flow(Screen.INSTRUCTIONS, **classic)) == "YN"
    assert touch.strip_keys(_started("SHORT")) == "YN"       # INTRO_PROMPT
    assert touch.strip_keys(_flow(Screen.GAME_SELECTION)) == "12345"
    assert touch.strip_keys(
        _original(_flow(Screen.GAME_SELECTION, **classic))) == "1234"
    for screen in (Screen.TITLE, Screen.OPTIONS, Screen.MANUAL, Screen.ENDED,
                   Screen.NOTICE, Screen.INTRO_LEGEND, Screen.CREDITS):
        assert touch.strip_keys(_flow(screen)) == "", screen
    r._turns_on = False
    assert touch.strip_keys(_playing("FULL")) == ""
    r._turns_on = True
    assert touch.strip_keys(_playing("FULL")) == "K"


def _press(r: PygameRenderer, touch: TouchInput, flow: Any, name: str) -> None:
    """A strip key pressed, then one pass of the app loop's input step."""
    touch.key(name, flow)
    for event in r.poll_input(flow.screen):
        flow.handle(event)


@check
def strip_keys_do_what_the_desktop_keys_do() -> None:
    from _render_scenarios import _flow, _original, _started
    from alien_remake.core.modes import FrontEnd
    classic = {"front_end": FrontEnd.CLASSIC}
    r = _renderer()
    touch = TouchInput(r)
    r.poll_input(Screen.WELCOME)                 # the stick is plugged in

    # Every key the strip offers leaves its screen or is taken by the flow.
    cases = [
        (lambda: _flow(Screen.WELCOME, **classic), "1Q"),
        (lambda: _flow(Screen.INSTRUCTIONS, **classic), "YN"),
        (lambda: _started("SHORT"), "YN"),
        (lambda: _flow(Screen.GAME_SELECTION), "12345"),
        (lambda: _original(_flow(Screen.GAME_SELECTION, **classic)), "1234"),
    ]
    for make, keys in cases:
        assert touch.strip_keys(make()) == keys
        for name in keys:
            flow = make()
            r.set_front_end(flow.front_end)
            start = flow.screen
            _press(r, touch, flow, name)
            assert flow.screen is not start, (start, name)

    # CLASSIC selection: 1 and 2 arrive without the Ctrl chord, by the pad's
    # select buttons, exactly once each.
    flow = _original(_flow(Screen.GAME_SELECTION, **classic))
    r.set_front_end(FrontEnd.CLASSIC)
    touch.key("2", flow)
    from alien_remake.core.flow import InputEvent
    assert r.poll_input(Screen.GAME_SELECTION) == [InputEvent.SELECT_SHORT]
    assert r.poll_input(Screen.GAME_SELECTION) == []

    # K in play is the desktop's skip-turn key, and only with turns on.
    p, pflow = _play(pointer=False)
    tp = TouchInput(p)
    p._turns_on = True
    tp.key("K", pflow)
    p.poll_input(Screen.PLAYING)
    assert p.poll_skip_turn() is True


@check
def labels_come_from_the_games_charset() -> None:
    r = _renderer()
    touch = TouchInput(r)
    for text in ("1", "2", "3", "4", "5", "Q", "Y", "N", "K"):
        got = touch.label(text)
        assert got is not None, text
        w, h, data = got
        assert (w, h) == (8 * len(text), 8) and len(data) == w * h
        assert 0 < data.count(255) < w * h and set(data) <= {0, 255}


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
        pglite.detach_joystick()         # each check plugs in its own
        pglite._EVENTS.clear()
        fn()
        print(f"ok {fn.__name__}")
