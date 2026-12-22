"""The CRT chain's two reworked stages against their plain formulas.

Box F2 of the efficiency goal. The chroma bleed and the noise were changed to
work one channel at a time (numpy runs a far longer inner loop that way:
3.4 ms -> 1.0 ms and 1.0 ms -> 0.4 ms at the phone's 481x216). The numbers
must not change, so each stage is run alone here and compared with the
formula as it was first written: `np.roll` for the taps, one broadcast
subtraction, int32 for the luma sum.
"""

from __future__ import annotations

import numpy as np
import pytest

from alien_remake.render.crt import CrtProcessor, CrtSettings

#: Everything off but the stage under test.
BARE = CrtSettings(
    enabled=True, scanlines=False, chroma_bleed=False, noise=False,
    interlace=False, bloom=False, motion_blur=0.0, raster=False, mask=False,
)
SIZES = [(481, 216), (320, 200), (7, 5), (2, 2), (1, 3)]


def _frames(size: tuple[int, int]) -> list[np.ndarray]:
    rng = np.random.default_rng(size[0] * 1000 + size[1])
    w, h = size
    white = np.full((w, h, 3), 255, np.uint8)
    stripes = np.zeros((w, h, 3), np.uint8)
    stripes[::2] = 255                       # the hardest edge chroma can get
    primaries = np.zeros((w, h, 3), np.uint8)
    primaries[:, ::2, 0] = 255
    primaries[:, 1::2, 2] = 255
    return [np.zeros((w, h, 3), np.uint8), white, stripes, primaries] + [
        rng.integers(0, 256, (w, h, 3), dtype=np.uint8) for _ in range(4)
    ] + [rng.choice(np.array([0, 1, 127, 128, 254, 255], np.uint8), (w, h, 3))]


def _chroma_reference(a: np.ndarray, k: int) -> np.ndarray:
    i = a.astype(np.int16)
    luma = (
        (77 * a[:, :, 0].astype(np.int32)
         + 150 * a[:, :, 1].astype(np.int32)
         + 29 * a[:, :, 2].astype(np.int32)) >> 8
    ).astype(np.int16)[:, :, None]
    chroma = i - luma
    acc = chroma.copy()
    for shift in range(1, k + 1):
        acc += np.roll(chroma, shift, axis=0)
    return np.clip(luma + acc // (k + 1), 0, 255).astype(np.uint8)


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("width", [1, 2, 3, 5])
def test_chroma_bleed_is_the_plain_formula(size: tuple[int, int], width: int) -> None:
    proc = CrtProcessor(
        size, BARE.replace(chroma_bleed=True, chroma_bleed_width=width))
    for frame in _frames(size):
        before = frame.copy()
        out = proc.process(frame)
        assert np.array_equal(frame, before), "the input was modified"
        assert out.dtype == np.uint8
        assert np.array_equal(out, _chroma_reference(frame, width))


@pytest.mark.parametrize("size", SIZES)
@pytest.mark.parametrize("amount", [1, 4, 7, 255])
def test_noise_is_the_plain_formula(size: tuple[int, int], amount: int) -> None:
    proc = CrtProcessor(size, BARE.replace(noise=True, noise_amount=amount))
    for n, frame in enumerate(_frames(size)):
        proc.advance(1 / 30)
        noise = proc._scaled_noise(amount)            # this tube frame's field
        assert noise.shape == (size[0], size[1], 1)
        want = np.clip(frame.astype(np.int16) + noise, 0, 255).astype(np.uint8)
        assert np.array_equal(proc.process(frame), want), n
