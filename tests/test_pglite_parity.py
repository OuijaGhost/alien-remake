"""`render.pglite` draws exactly what pygame draws.

The Android build runs the desktop renderer on `render.pglite` (a numpy
stand-in for pygame), so the phone shows every screen the desktop shows only
if the two are pixel-identical. Two layers of proof:

* **primitives** — each drawing call the renderer uses, against real
  pygame-ce, including clipping, colour keys, the two blend flags and
  nearest-neighbour scaling at awkward sizes;
* **every screen** — `_render_scenarios.capture()` drawn once with real
  pygame here and once in a subprocess with pglite installed as pygame
  (pglite cannot share a process with real pygame), compared frame by frame.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pygame = pytest.importorskip("pygame")

from alien_remake.render import pglite  # noqa: E402

HERE = Path(__file__).resolve().parent


# --------------------------------------------------------------------------
# primitives
# --------------------------------------------------------------------------


def _real_rgb(s: "pygame.Surface") -> "np.ndarray":
    return np.asarray(pygame.surfarray.array3d(s)).transpose(1, 0, 2)


def _pair(w: int, h: int) -> tuple["pygame.Surface", pglite.Surface]:
    return pygame.Surface((w, h)), pglite.Surface((w, h))


def _same(real: "pygame.Surface", lite: pglite.Surface) -> None:
    diff = np.argwhere(np.any(_real_rgb(real) != lite.rgb, axis=2))
    assert len(diff) == 0, f"{len(diff)} pixels differ, first at {diff[0]}"


def _paint_pattern(real: "pygame.Surface", lite: pglite.Surface) -> None:
    w, h = real.get_size()
    for y in range(h):
        for x in range(w):
            c = ((x * 37) & 255, (y * 53) & 255, ((x + y) * 11) & 255)
            real.set_at((x, y), c)
            lite.set_at((x, y), c)


@pytest.mark.parametrize("rect", [
    None, (3, 4, 10, 6), (-5, -5, 12, 12), (15, 9, 40, 40), (30, 30, 5, 5),
    (2, 2, 0, 4), pygame.Rect(1, 1, 3, 3),
])
def test_fill_clips_like_pygame(rect: object) -> None:
    real, lite = _pair(20, 12)
    real.fill((1, 2, 3))
    lite.fill((1, 2, 3))
    r = rect if not isinstance(rect, pygame.Rect) else tuple(rect)
    real.fill((200, 100, 50), r)
    lite.fill((200, 100, 50), r)
    _same(real, lite)


@pytest.mark.parametrize("size,rect", [
    ((481, 216), None),                    # the phone's whole window
    ((700, 9), (3, 2, 690, 5)),            # wider than the cached colour row
    ((1300, 4), None),
])
def test_wide_fills_like_pygame(size: tuple[int, int], rect: object) -> None:
    """Fills copy from a cached row of the colour (a 75x faster path); every
    width, including ones past the cached row's length, must still be the
    colour pygame fills."""
    real, lite = _pair(*size)
    for colour in ((9, 8, 7), (255, 0, 128), (9, 8, 7)):
        real.fill(colour, rect)
        lite.fill(colour, rect)
        _same(real, lite)


@pytest.mark.parametrize("dest,area", [
    ((0, 0), None), ((5, 3), None), ((-4, -2), None), ((15, 8), None),
    ((2, 2), (1, 1, 4, 3)), ((-1, 0), (-2, -2, 6, 6)), ((3, 3), (5, 5, 20, 20)),
])
@pytest.mark.parametrize("colorkey", [None, (0, 0, 0), (74, 159, 132)])
def test_blit_clips_and_keys_like_pygame(dest: tuple[int, int], area: object,
                                         colorkey: object) -> None:
    real_src, lite_src = _pair(8, 6)
    _paint_pattern(real_src, lite_src)
    real_src.fill((0, 0, 0), (2, 2, 3, 2))
    lite_src.fill((0, 0, 0), (2, 2, 3, 2))
    if colorkey is not None:
        real_src.set_colorkey(colorkey)
        lite_src.set_colorkey(colorkey)
    real, lite = _pair(20, 12)
    real.fill((9, 9, 9))
    lite.fill((9, 9, 9))
    real.blit(real_src, dest, area)
    lite.blit(lite_src, dest, area)
    _same(real, lite)


@pytest.mark.parametrize("rect,width", [
    ((2, 2, 10, 6), 0), ((2, 2, 10, 6), 1), ((0, 0, 20, 12), 1),
    ((-3, 4, 10, 5), 1), ((5, 5, 1, 1), 1), ((4, 4, 6, 6), 2),
])
def test_draw_rect_like_pygame(rect: tuple[int, int, int, int], width: int) -> None:
    real, lite = _pair(20, 12)
    pygame.draw.rect(real, (10, 220, 30), pygame.Rect(rect), width)
    pglite._draw_rect(lite, (10, 220, 30), pglite.Rect(rect), width)
    _same(real, lite)


@pytest.mark.parametrize("flag", ["BLEND_RGB_MULT", "BLEND_RGB_ADD"])
def test_blend_flags_like_pygame(flag: str) -> None:
    real_src, lite_src = _pair(8, 6)
    _paint_pattern(real_src, lite_src)
    real, lite = _pair(10, 8)
    real.fill((180, 90, 45))
    lite.fill((180, 90, 45))
    real.blit(real_src, (1, 1), special_flags=getattr(pygame, flag))
    lite.blit(lite_src, (1, 1), special_flags=getattr(pglite, flag))
    _same(real, lite)


@pytest.mark.parametrize("size", [(320, 200), (640, 400), (960, 600),
                                  (321, 7), (100, 2), (1000, 333), (7, 450),
                                  (32, 20)])   # its own size: the copy path
def test_scale_samples_like_pygame(size: tuple[int, int]) -> None:
    real_src, lite_src = _pair(32, 20)
    _paint_pattern(real_src, lite_src)
    real = pygame.transform.scale(real_src, size)
    lite = pglite._scale(lite_src, size)
    _same(real, lite)


def test_install_refuses_to_replace_real_pygame() -> None:
    # Real pygame is already imported in this process.
    with pytest.raises(RuntimeError):
        pglite.install()


# --------------------------------------------------------------------------
# every screen
# --------------------------------------------------------------------------

sys.path.insert(0, str(HERE))
import _render_scenarios as scenarios  # noqa: E402

needs_charset = pytest.mark.skipif(
    not scenarios.CHARSET.exists(),
    reason="needs the derived charset (out/charset.bin)",
)


@pytest.fixture(scope="module")
def lite_frames(tmp_path_factory: pytest.TempPathFactory) -> dict[str, object]:
    out = tmp_path_factory.mktemp("pglite") / "frames.npz"
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(HERE.parent / "src"), env.get("PYTHONPATH", "")]
    )
    proc = subprocess.run(
        [sys.executable, str(HERE / "_render_scenarios.py"), str(out)],
        capture_output=True, text=True, env=env, cwd=str(HERE.parent),
        timeout=600,
    )
    assert proc.returncode == 0, proc.stderr[-4000:]
    with np.load(out) as data:
        return {k: data[k] for k in data.files}


@needs_charset
def test_every_screen_is_pixel_identical(lite_frames: dict[str, object]) -> None:
    compared = 0
    screens: set[str] = set()
    for name, rgb, border in scenarios.capture():
        assert name in lite_frames, f"pglite run has no frame {name}"
        lite = lite_frames[name]
        diff = np.argwhere(np.any(lite != rgb, axis=2))
        assert len(diff) == 0, (
            f"{name}: {len(diff)} pixels differ, first at {diff[0].tolist()} "
            f"(pygame {rgb[tuple(diff[0])].tolist()}, "
            f"pglite {lite[tuple(diff[0])].tolist()})"
        )
        assert tuple(lite_frames["border:" + name]) == border, name
        compared += 1
        screens.add(name.rsplit(":", 1)[1])
    # Every screen of the game, not a handful that happen to agree.
    from alien_remake.core.flow import Screen
    assert screens == {s.name for s in Screen}, (
        f"not covered: {sorted({s.name for s in Screen} - screens)}"
    )
    assert compared >= 70
