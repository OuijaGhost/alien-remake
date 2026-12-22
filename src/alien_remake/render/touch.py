"""Touch input for the phone: touches become the events the desktop reads.

The phone runs the desktop's own :class:`~alien_remake.render.pygame_app.
PygameRenderer` on :mod:`alien_remake.render.pglite`. Nothing here decides
what a touch *means*: each touch is posted as the SDL event a desktop player
would have produced (a left click, a key press, a joystick), and the
renderer's own ``poll_input`` handles it exactly as on the desktop. So the
pointer gate under ORIGINAL (``options.pointer_allowed``), the hit-testing,
the Ctrl chord and the joystick's 7.83 Hz repeat all stay the desktop's code.
The choices this module does make are the owner's (DEC-048 in
``docs/ANDROID_INPUT.md``).
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from alien_remake.render import pglite

if TYPE_CHECKING:  # pragma: no cover
    from alien_remake.core.flow import GameFlow
    from alien_remake.render.pygame_app import PygameRenderer

#: The smallest touch target Android's accessibility guidance allows, in dp.
MIN_TOUCH_DP = 48
#: One character cell, the height of a panel row, in field pixels.
_CELL = 8


def touch_slop(scale: int, density: float, desktop_slop: int) -> int:
    """`POINTER_SLOP` for a phone showing the field at ``scale`` device pixels
    per field pixel, ``density`` device pixels per dp.

    **P2: the hit target grows, the drawing does not.** The desktop's
    ``_hot_at`` already answers a near miss with the nearest region within
    ``POINTER_SLOP`` field pixels (an exact hit always wins, so adjacent rows
    never fight over a pixel). This only sizes that distance so a one-cell
    target with nothing around it is at least :data:`MIN_TOUCH_DP` across:
    ``(48 dp in field pixels - 8) / 2`` each side. Never below the desktop's
    own value.
    """
    target = MIN_TOUCH_DP * density / max(1, scale)
    return max(desktop_slop, math.ceil((target - _CELL) / 2))


class TouchInput:
    """Turns the phone's touches into desktop events for one renderer."""

    def __init__(self, renderer: PygameRenderer) -> None:
        self._renderer = renderer
        self._desktop_slop = renderer.POINTER_SLOP
        #: The on-screen stick is a joystick to the renderer: it finds it at
        #: the next ``poll_input`` (a hot-plug) and polls it every frame.
        self._stick = pglite.attach_joystick()

    def stick(self, dx: int, dy: int) -> None:
        """The on-screen stick's direction: dx -1/0/+1 (left/right), dy
        -1/0/+1 (up/down); (0, 0) when released.

        **P3.** Only the position is passed on. The renderer's
        ``_poll_joystick`` fires once on the push and then repeats at
        `constants.JOY_REPEAT_HZ` (7.83 Hz, T5 / DISC-358) while it is held,
        exactly as for a real stick.
        """
        self._stick.set_direction(dx, dy)

    def fire(self) -> None:
        """The FIRE button: the desktop's Space key.

        Space and the joystick button are the same fire in play
        (``_handle_play_key(K_SPACE)``) and the same `InputEvent.FIRE` off
        it. Space is used, not a pad button, because the desktop's pad path
        swallows fire on GAME_SELECTION where UPDATED's highlight bar
        (DEC-047) takes it from the keyboard.
        """
        pglite.post(pglite.key_event("SPACE"))

    def back(self) -> None:
        """The BACK button: the desktop's Escape key (backs out of the panel
        in play, ABANDON elsewhere; it never closes the game, DISC-261/262)."""
        pglite.post(pglite.key_event("ESCAPE"))

    def strip_keys(self, flow: GameFlow) -> str:
        """The keys the current screen reads that the stick, FIRE and BACK do
        not already send, one character each, for the on-screen key strip.

        **P4.** Read off `GameFlow`'s own handlers: WELCOME takes ``1`` and
        ``Q``; the two Y-or-N prompts take ``Y`` and ``N``; GAME_SELECTION
        takes one digit per row it draws (`_selection_row_events`, so no
        ``5`` under ORIGINAL); play takes ``K`` (skip turn) only while turns
        are on. Every other screen is left by FIRE, so its strip is empty.
        """
        from alien_remake.core.flow import Screen
        screen = flow.screen
        if screen is Screen.WELCOME:
            return "1Q"
        if screen in (Screen.INSTRUCTIONS, Screen.INTRO_PROMPT):
            return "YN"
        if screen is Screen.GAME_SELECTION:
            return "12345"[:len(flow._selection_row_events())]
        if screen is Screen.PLAYING and self._renderer._turns_on:
            return "K"
        return ""

    def key(self, name: str, flow: GameFlow) -> None:
        """One key of the strip, pressed.

        A key press, as the desktop's keyboard sends it — except ``1`` and
        ``2`` on GAME_SELECTION, which go through the joystick's two select
        buttons: the CLASSIC front end reads those keys only with Ctrl held,
        and the pad's buttons are the desktop's own chord-free way to the
        same two events (DISC-248; the owner's choice, DEC-048).
        """
        from alien_remake.core.flow import Screen
        from alien_remake.render import pygame_app
        if flow.screen is Screen.GAME_SELECTION and name in ("1", "2"):
            self._stick.pulse(pygame_app._JOY_BTN_SELECT_FULL if name == "1"
                              else pygame_app._JOY_BTN_SELECT_SHORT)
            return
        pglite.post(pglite.key_event(name.lower()))

    def label(self, text: str) -> tuple[int, int, bytes] | None:
        """``text`` in the game's own charset as (width, height, one byte per
        pixel: 255 ink, 0 paper), or None if a character is not in it."""
        surf = self._renderer._render_c64_text(text, (255, 255, 255), (0, 0, 0))
        if surf is None:
            return None
        w, h = surf.get_size()
        rgb: Any = getattr(surf, "rgb")   # a pglite Surface: [h, w, 3] uint8
        return w, h, bytes(rgb[:, :, 0].tobytes())

    def set_geometry(self, scale: int, density: float,
                     screen: tuple[int, int] | None = None) -> int:
        """The phone's picture scale, screen density and (if given) screen
        size in device pixels; returns the slop.

        **The renderer's window becomes the whole screen, at C64 resolution**
        (the screen divided by the picture's scale). The renderer then
        presents exactly as on the desktop - the border, the turn indicator
        it draws there, and the CRT chain when that is on, which runs over
        the border too (DISC-268) - and the phone only scales the result up.
        The resize arrives as the desktop's own `VIDEORESIZE`.
        """
        slop = touch_slop(scale, density, self._desktop_slop)
        self._renderer.POINTER_SLOP = slop
        if screen is not None:
            pglite.post(pglite.resize_event(
                -(-screen[0] // scale), -(-screen[1] // scale)))
        return slop

    def tap(self, fx: float, fy: float) -> None:
        """A tap at field pixel (``fx``, ``fy``) of the 320x200 picture.

        Posted as a left click at the matching *window* position (the field's
        place in the renderer's window, `field_rect`), so the desktop's
        `_canvas_pos` inverts it to the same field pixel. Under ORIGINAL the
        desktop's ``poll_input`` drops it, as it drops a mouse click.
        """
        rect = self._renderer.field_rect()
        pglite.post(pglite.click_event(
            (rect.x + math.floor(fx), rect.y + math.floor(fy))))
