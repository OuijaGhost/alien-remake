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
from typing import TYPE_CHECKING

from alien_remake.render import pglite

if TYPE_CHECKING:  # pragma: no cover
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

    def set_geometry(self, scale: int, density: float) -> int:
        """The phone's picture scale and screen density; returns the slop."""
        slop = touch_slop(scale, density, self._desktop_slop)
        self._renderer.POINTER_SLOP = slop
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
