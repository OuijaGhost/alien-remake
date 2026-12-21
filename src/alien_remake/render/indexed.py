"""A pygame-free 320x200 frame of C64 colour indices (the Android proof).

The desktop renderer draws RGB into a pygame ``Surface``. A phone has no
pygame-ce build, so the Android proof of concept draws here instead: one byte
per pixel, each a C64 colour index (0-15), exactly what the VIC-II itself
chooses per pixel. The host (Kotlin) maps indices to RGB with the same
:data:`~alien_remake.render.c64.PALETTE`, so the colours match the desktop.

**Only the title screen so far.** It is drawn from the same decoded ROM tables
the desktop uses (:mod:`alien_remake.screens.title`) with the same rules:
the egg's multicolor bit-pairs (``init_c $5DEB``), the five letters spelling
in, and the cut-out epigraph whose glyph 0-bits show the light-green
``$D021``. :func:`draw_cells` is a measuring tool, not a screen: it fills all
1000 cells through the glyph path, the per-frame cost a full play screen would
have, so the proof can say whether that fits in a frame too.
"""

from __future__ import annotations

import numpy as np
import numpy.typing as npt

from ..screens import colours
from ..screens.title import (
    EGG_MC, EGG_SPRITES, EPIGRAPH1, EPIGRAPH1_AT, EPIGRAPH2, EPIGRAPH2_AT,
    TITLE_LETTER_CODES, TITLE_LETTER_COLS, TITLE_LETTER_ROW,
)
from .layout import _C64_CELL, _COLS, _HEIGHT, _ROWS, _SPRITE_BANK_BASE, _WIDTH
from .tiles import TileSet

#: No egg pixel at this spot (bit-pair 00 is transparent).
_CLEAR = 255


class IndexedFrame:
    """The 320x200 field as C64 colour indices, plus the border colour."""

    def __init__(self) -> None:
        self.pixels = np.zeros((_HEIGHT, _WIDTH), dtype=np.uint8)
        self.border = colours.BLACK

    def tobytes(self) -> bytes:
        return self.pixels.tobytes()


class IndexedRenderer:
    """Rasterises screens from a :class:`TileSet` into an :class:`IndexedFrame`."""

    def __init__(self, tiles: TileSet) -> None:
        self.tiles = tiles
        #: Each glyph as an 8x8 bool array (True = the glyph's 1-bit).
        self._glyphs = np.array(
            [np.array(g, dtype=bool) for g in tiles.glyphs], dtype=bool
        )
        self._egg = self._compose_egg()

    def _compose_egg(self) -> npt.NDArray[np.uint8]:
        """The title's 8 multicolor egg sprites as one index layer.

        The decode is the desktop's (`frontend._title_egg_surface`): 21 rows of
        3 bytes per sprite, each bit-pair a 2-pixel-wide multicolor pixel, VIC
        coordinates less the field origin (24, 50).
        """
        layer = np.full((_HEIGHT, _WIDTH), _CLEAR, dtype=np.uint8)
        region = self.tiles.region
        for ptr, vx, vy in EGG_SPRITES:
            off = ptr * 64 - _SPRITE_BANK_BASE
            data = region[off:off + 63]
            x0, y0 = vx - 24, vy - 50
            for row in range(21):
                for bcol in range(3):
                    b = data[row * 3 + bcol]
                    for pair in range(4):
                        val = (b >> (6 - 2 * pair)) & 3
                        if val == 0:
                            continue
                        x = x0 + (bcol * 4 + pair) * 2
                        y = y0 + row
                        if 0 <= y < _HEIGHT and 0 <= x < _WIDTH - 1:
                            layer[y, x:x + 2] = EGG_MC[val]
        return layer

    def _cutout(self, frame: IndexedFrame, codes: "bytes | tuple[int, ...]",
                col: int, row: int, colour: int) -> None:
        """Cut-out text: the glyph's 0-bits take ``colour`` (`_blit_c64_text`)."""
        px = frame.pixels
        y = row * _C64_CELL
        for i, code in enumerate(codes):
            x = (col + i) * _C64_CELL
            cell = px[y:y + _C64_CELL, x:x + _C64_CELL]
            cell[~self._glyphs[code % len(self._glyphs)]] = colour

    def draw_title(self, frame: IndexedFrame, letters_shown: int) -> None:
        """The title card (`_draw_title`): black field, egg, letters, epigraph."""
        px = frame.pixels
        px.fill(colours.BLACK)
        np.copyto(px, self._egg, where=self._egg != _CLEAR)
        green = colours.LIGHT_GREEN
        for i in range(letters_shown):
            self._cutout(frame, (TITLE_LETTER_CODES[i],), TITLE_LETTER_COLS[i],
                         TITLE_LETTER_ROW, green)
        self._cutout(frame, EPIGRAPH1, *EPIGRAPH1_AT, green)
        self._cutout(frame, EPIGRAPH2, *EPIGRAPH2_AT, green)
        # [C-live] D-145: the title's border is black.
        frame.border = colours.BLACK

    def draw_cells(self, frame: IndexedFrame, seed: int) -> None:
        """**Measuring only, not a screen.** All 1000 cells through the glyph
        path, foreground on background, as a full play-screen redraw costs."""
        px = frame.pixels.reshape(_ROWS, _C64_CELL, _COLS, _C64_CELL)
        idx = (np.arange(_ROWS * _COLS) + seed) % len(self._glyphs)
        glyphs = self._glyphs[idx].reshape(_ROWS, _COLS, _C64_CELL, _C64_CELL)
        fg = ((np.arange(_ROWS * _COLS) + seed) % 15 + 1).astype(np.uint8)
        cells = np.where(
            glyphs, fg.reshape(_ROWS, _COLS)[:, :, None, None], np.uint8(colours.BLACK)
        )
        px[:] = cells.transpose(0, 2, 1, 3)
