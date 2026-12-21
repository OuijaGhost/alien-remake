"""The Android proof's pygame-free title must equal the desktop's, pixel for pixel.

`render.indexed` draws the title from the same ROM tables (`screens.title`) as
`render.frontend`, but through numpy instead of pygame. The two are compared
here at every stage of the letter reveal: the desktop surface is mapped back
from RGB to C64 indices through the shared palette, and must match exactly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

from alien_remake.core.flow import GameFlow, Screen
from alien_remake.render import c64
from alien_remake.render.indexed import IndexedFrame, IndexedRenderer
from alien_remake.render.tiles import load

CHARSET = Path("out") / "charset.bin"
pytestmark = pytest.mark.skipif(
    not CHARSET.exists(), reason="needs the derived charset (out/charset.bin)"
)


def _desktop_title(letters_ticks: int) -> "np.ndarray":
    pygame_app = pytest.importorskip("alien_remake.render.pygame_app")
    r = pygame_app.PygameRenderer(scale=2, tiles=load(CHARSET), intro_wav=None)
    try:
        flow = GameFlow()
        flow.screen = Screen.TITLE
        flow._screen_ticks = letters_ticks
        r.draw(flow)
        import pygame
        rgb = pygame.surfarray.array3d(r._surface).transpose(1, 0, 2)
    finally:
        r.close()
    lookup = {colour: i for i, colour in enumerate(c64.PALETTE)}
    return np.array(
        [[lookup[tuple(int(v) for v in px)] for px in row] for row in rgb],
        dtype=np.uint8,
    )


@pytest.mark.parametrize("letters", [0, 1, 3, 5])
def test_indexed_title_matches_the_desktop_title(letters: int) -> None:
    from alien_remake.core import constants
    ticks = int(letters * constants.TITLE_DELAY_LONG_TICKS) + 1
    flow = GameFlow()
    flow.screen = Screen.TITLE
    flow._screen_ticks = ticks
    assert flow.title_letters_shown == letters

    frame = IndexedFrame()
    IndexedRenderer(load(CHARSET)).draw_title(frame, flow.title_letters_shown)
    desktop = _desktop_title(ticks)
    assert desktop.shape == frame.pixels.shape
    diff = np.argwhere(desktop != frame.pixels)
    assert diff.size == 0, f"{len(diff)} pixels differ, first at {diff[:3].tolist()}"
    assert int((frame.pixels != c64.BLACK).sum()) > 1000, "a blank title proves nothing"
    assert frame.border == c64.BLACK
