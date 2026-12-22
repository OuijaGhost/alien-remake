"""The title screen, decoded from the ROM — no pygame, no drawing.

Split out of :mod:`alien_remake.render.frontend` for the same reason as
:mod:`.panels` and :mod:`.ending` (DISC-240): these are the ROM's own screen
codes, cells and sprite table (`init_c $5DEB` / `$5E74`), and they were only
readable with pygame installed. The Android proof of concept draws the title
from these same tables without pygame, so both backends read one source.

**Colours are C64 palette indices, not RGB.**
"""

from __future__ import annotations

from . import colours as c64

# The title text, exactly as init_c/$5E74 writes it. The five "ALIEN" letters
# are the game's own glyphs $81/$8C/$89/$85/$8E on row 1 at columns 9,14,19,24,29
# (screen $0431/$0436/$043B/$0440/$0445); the epigraph screen codes go to row 22
# col 3 ($0773) and row 24 col 23 ($07D7). It is **cut-out** text: the glyph's
# 0-bits show the $D021 light-green background through the solid-black field, so
# the colour is light green (index $0D), not white — no colour-RAM write occurs.
TITLE_LETTER_CODES = (0x81, 0x8C, 0x89, 0x85, 0x8E)
TITLE_LETTER_COLS = (9, 14, 19, 24, 29)
TITLE_LETTER_ROW = 1
# The two epigraph strings as the game's raw screen codes (from $5E4A / $5E67) —
# rendered through the game's charset they read 'We live as we dream : Alone' and
# 'JOSEPH CONRAD'. Kept as codes (not ASCII) so the exact custom glyphs are used.
EPIGRAPH1 = bytes((
    0xC9, 0x97, 0x05, 0xA0, 0x0C, 0x09, 0x16, 0x05, 0xA0, 0x01, 0x13, 0xA0,
    0x17, 0x05, 0xA0, 0x04, 0x12, 0x05, 0x01, 0x0D, 0xA0, 0x1C, 0xA0, 0x81,
    0x0C, 0x0F, 0x0E, 0x05, 0xC9,
))
EPIGRAPH1_AT = (3, 22)           # (col, row)
EPIGRAPH2 = bytes((
    0x8A, 0x0F, 0x13, 0x05, 0x10, 0x08, 0xA0, 0x83, 0x0F, 0x0E, 0x12, 0x01, 0x04,
))
EPIGRAPH2_AT = (23, 24)

# The title's alien egg is **8 multicolor sprites**, not one (init_c $5DEB,
# verified against ALIEN.prg): sprite pointers $C9-$D0 → graphics-bank
# $3240-$343F, all sprite colour 5 (green) with shared multicolor $D025=7
# (yellow) / $D026=1 (white), positioned by the 16-byte table at $5DDB. Each
# tuple is (pointer, VIC-X, VIC-Y); screen pixel = (X-24, Y-50). The layout is
# 2-3-3 (a narrow top over two wider rows) — the egg cracked open over its nest.
EGG_SPRITES = (
    (0xC9, 157, 106), (0xCA, 181, 106),
    (0xCB, 145, 127), (0xCC, 169, 127), (0xCD, 193, 127),
    (0xCE, 145, 148), (0xCF, 169, 148), (0xD0, 193, 148),
)
# Multicolor bit-pair → C64 colour index: 01=$D025 yellow, 10=sprite colour
# (green), 11=$D026 white (00 is transparent).
EGG_MC = {1: c64.YELLOW, 2: c64.GREEN, 3: c64.WHITE}
