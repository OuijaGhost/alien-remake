"""A numpy stand-in for the part of pygame the renderer draws with.

**Why this exists.** The Android build cannot install pygame (there is no
Chaquopy wheel for it), but the whole desktop renderer — every screen, ~9,000
lines in `render/` — draws through a small part of pygame: plain surfaces,
`fill`, `blit` (with a colour key), `set_at`, `draw.rect`, nearest-neighbour
`transform.scale`, and the two `BLEND_RGB_*` flags. Re-creating that part in
numpy lets the *same* renderer run on the phone, so every screen is the
desktop's by construction instead of by a second, hand-ported copy that could
drift. `tests/test_pglite_parity.py` draws every screen through both and
requires the pixels to be identical.

**Only what the renderer uses.** Everything else the renderer touches outside
drawing (window, events, mixer, fonts, image files) is a harmless stub: the
Android backend reads `PygameRenderer._surface` and never presents a window;
the music has its own stream; supplied art files are a desktop option.

Install with `install()` *before* anything imports pygame. It refuses to
replace a real pygame that is already loaded.
"""

from __future__ import annotations

import sys
from collections import deque
import time as _time
import types
from typing import Any, Iterator, Sequence

import numpy as np
import numpy.typing as npt

__all__ = ["install", "Surface", "Rect"]

# --------------------------------------------------------------------------
# constants
# --------------------------------------------------------------------------

SRCALPHA = 0x00010000
RESIZABLE = 0x00000010
SCALED = 0x00000200
FULLSCREEN = 0x80000000
BLEND_RGB_ADD = 0x1
BLEND_RGB_MULT = 0x3

QUIT = 0x100
KEYDOWN = 0x300
KEYUP = 0x301
MOUSEMOTION = 0x400
MOUSEBUTTONDOWN = 0x401
MOUSEBUTTONUP = 0x402
MOUSEWHEEL = 0x403
JOYDEVICEADDED = 0x605
JOYDEVICEREMOVED = 0x606
VIDEORESIZE = 0x8001
KMOD_NONE = 0
KMOD_CTRL = 0x00C0
KMOD_ALT = 0x0300
KMOD_SHIFT = 0x0003

_KEYS: dict[str, int] = {}


def _key_constant(name: str) -> int:
    """`K_*` values: unique, stable ints. The host posts key events built
    from these same constants (`key_event`), so only uniqueness matters."""
    if name not in _KEYS:
        _KEYS[name] = 0x4000_0000 + len(_KEYS)
    return _KEYS[name]


class error(RuntimeError):
    """`pygame.error`."""


# --------------------------------------------------------------------------
# Rect
# --------------------------------------------------------------------------


class Rect:
    """The parts of `pygame.Rect` the renderer uses."""

    __slots__ = ("x", "y", "w", "h")
    x: int
    y: int
    w: int
    h: int

    def __init__(self, *args: Any) -> None:
        if len(args) == 1:
            a = args[0]
            if isinstance(a, Rect):
                args = (a.x, a.y, a.w, a.h)
            else:
                args = tuple(a)
        if len(args) == 2:
            (x, y), (w, h) = args
        else:
            x, y, w, h = args
        self.x, self.y, self.w, self.h = int(x), int(y), int(w), int(h)

    # attributes ---------------------------------------------------------
    width = property(lambda s: s.w, lambda s, v: setattr(s, "w", int(v)))
    height = property(lambda s: s.h, lambda s, v: setattr(s, "h", int(v)))
    left = property(lambda s: s.x, lambda s, v: setattr(s, "x", int(v)))
    top = property(lambda s: s.y, lambda s, v: setattr(s, "y", int(v)))
    right = property(lambda s: s.x + s.w)
    bottom = property(lambda s: s.y + s.h)
    size = property(lambda s: (s.w, s.h))
    topleft = property(lambda s: (s.x, s.y))
    topright = property(lambda s: (s.x + s.w, s.y))
    bottomleft = property(lambda s: (s.x, s.y + s.h))
    bottomright = property(lambda s: (s.x + s.w, s.y + s.h))
    center = property(lambda s: (s.x + s.w // 2, s.y + s.h // 2))
    centerx = property(lambda s: s.x + s.w // 2)
    centery = property(lambda s: s.y + s.h // 2)

    def __iter__(self) -> Iterator[int]:
        return iter((self.x, self.y, self.w, self.h))

    def __getitem__(self, i: int) -> int:
        return (self.x, self.y, self.w, self.h)[i]

    def __len__(self) -> int:
        return 4

    def __eq__(self, other: object) -> bool:
        try:
            return tuple(self) == tuple(Rect(other))
        except Exception:
            return False

    def __repr__(self) -> str:
        return f"<rect({self.x}, {self.y}, {self.w}, {self.h})>"

    def copy(self) -> "Rect":
        return Rect(self.x, self.y, self.w, self.h)

    def move(self, dx: int, dy: int) -> "Rect":
        return Rect(self.x + dx, self.y + dy, self.w, self.h)

    def inflate(self, dx: int, dy: int) -> "Rect":
        return Rect(self.x - dx // 2, self.y - dy // 2, self.w + dx, self.h + dy)

    def clip(self, other: Any) -> "Rect":
        o = Rect(other)
        x0, y0 = max(self.x, o.x), max(self.y, o.y)
        x1, y1 = min(self.right, o.right), min(self.bottom, o.bottom)
        if x1 <= x0 or y1 <= y0:
            return Rect(self.x, self.y, 0, 0)
        return Rect(x0, y0, x1 - x0, y1 - y0)

    def collidepoint(self, *p: Any) -> bool:
        x, y = p if len(p) == 2 else p[0]
        return bool(self.x <= x < self.right and self.y <= y < self.bottom)

    def colliderect(self, other: Any) -> bool:
        o = Rect(other)
        return bool(self.x < o.right and o.x < self.right
                    and self.y < o.bottom and o.y < self.bottom)


def _rect(x: int, y: int, w: int, h: int) -> Rect:
    """A Rect without `__init__`'s argument parsing (returned by every call)."""
    r = Rect.__new__(Rect)
    r.x, r.y, r.w, r.h = x, y, w, h
    return r


def _as_rect(r: Any) -> Rect:
    return r if isinstance(r, Rect) else Rect(r)


_COLOURS: dict[Any, tuple[int, int, int, int]] = {}
#: The same colours as a ready **row** of pixels, [_FILL_WIDTH, 3] uint8.
#: Assigning one colour triple to a region makes numpy run its inner loop
#: over the three channels of each pixel; assigning a row of that colour
#: copies whole rows. Measured for the 481x216 window: 330 us against 4 us,
#: and fills were a fifth of a play frame.
_FILL: dict[tuple[int, int, int], npt.NDArray[Any]] = {}
_FILL_WIDTH = 512


def _fill_value(r: int, g: int, b: int, width: int = 1) -> npt.NDArray[Any]:
    """``width`` pixels of the colour, as [width, 3] uint8."""
    key = (r, g, b)
    hit = _FILL.get(key)
    if hit is None or len(hit) < width:
        hit = np.empty((max(width, _FILL_WIDTH), 3), dtype=np.uint8)
        hit[:] = key
        if len(_FILL) < 4096 or key in _FILL:
            _FILL[key] = hit
    return hit[:width]


def _rgb(colour: Any) -> tuple[int, int, int, int]:
    """A colour argument as (r, g, b, a). Tuples are cached: the renderer
    passes the same sixteen palette tuples thousands of times a frame."""
    if type(colour) is tuple:
        hit = _COLOURS.get(colour)
        if hit is not None:
            return hit
        hit = _rgb_slow(colour)
        if len(_COLOURS) < 4096:
            _COLOURS[colour] = hit
        return hit
    return _rgb_slow(colour)


def _rgb_slow(colour: Any) -> tuple[int, int, int, int]:
    if isinstance(colour, int):
        return ((colour >> 16) & 255, (colour >> 8) & 255, colour & 255, 255)
    c = tuple(int(v) for v in colour)
    if len(c) == 3:
        return (c[0], c[1], c[2], 255)
    return (c[0], c[1], c[2], c[3])


# --------------------------------------------------------------------------
# Surface
# --------------------------------------------------------------------------


class Surface:
    """An RGB (optionally RGBA) pixel array, row-major: ``rgb[y, x]``."""

    def __init__(self, size: Sequence[int], flags: int = 0, *_: Any) -> None:
        w, h = int(size[0]), int(size[1])
        self.rgb = np.zeros((h, w, 3), dtype=np.uint8)
        self.alpha: npt.NDArray[Any] | None = (
            np.zeros((h, w), dtype=np.uint8) if flags & SRCALPHA else None
        )
        self._colorkey: tuple[int, int, int] | None = None
        self._surface_alpha: int | None = None
        self._w, self._h = w, h
        #: Bumped by every write through this class, so the colour-key mask
        #: below can be cached: glyph and tile surfaces are built once and
        #: blitted thousands of times a frame.
        self._ver = 0
        self._mask_key: tuple[int, tuple[int, int, int]] | None = None
        self._mask: npt.NDArray[Any] | None = None

    # size ----------------------------------------------------------------
    def get_width(self) -> int:
        return self._w

    def get_height(self) -> int:
        return self._h

    def get_size(self) -> tuple[int, int]:
        return (self._w, self._h)

    def _key_mask(self) -> npt.NDArray[Any]:
        """Where this surface is *not* its colour key, for the whole surface."""
        key = (self._ver, self._colorkey)
        if self._mask_key != key or self._mask is None:
            ck = self._colorkey
            assert ck is not None
            rgb = self.rgb
            self._mask = ((rgb[..., 0] != ck[0]) | (rgb[..., 1] != ck[1])
                          | (rgb[..., 2] != ck[2]))
            self._mask_key = key  # type: ignore[assignment]
        return self._mask

    def get_rect(self, **kw: Any) -> Rect:
        r = Rect(0, 0, self.get_width(), self.get_height())
        for k, v in kw.items():
            if k == "topleft":
                r.x, r.y = v
            elif k == "center":
                r.x, r.y = v[0] - r.w // 2, v[1] - r.h // 2
            else:
                setattr(r, k, v)
        return r

    # state ---------------------------------------------------------------
    def copy(self) -> "Surface":
        s = Surface.__new__(Surface)
        s.rgb = self.rgb.copy()
        s.alpha = None if self.alpha is None else self.alpha.copy()
        s._colorkey = self._colorkey
        s._surface_alpha = self._surface_alpha
        s._w, s._h = self._w, self._h
        s._ver = 0
        s._mask_key = None
        s._mask = None
        return s

    def convert(self, *_: Any) -> "Surface":
        s = self.copy()
        s.alpha = None
        return s

    def convert_alpha(self, *_: Any) -> "Surface":
        s = self.copy()
        if s.alpha is None:
            s.alpha = np.full(s.rgb.shape[:2], 255, dtype=np.uint8)
        return s

    def set_colorkey(self, colour: Any = None, *_: Any) -> None:
        self._colorkey = None if colour is None else _rgb(colour)[:3]

    def get_colorkey(self) -> tuple[int, int, int, int] | None:
        return None if self._colorkey is None else (*self._colorkey, 255)

    def set_alpha(self, value: int | None, *_: Any) -> None:
        self._surface_alpha = None if value is None else int(value)

    def get_alpha(self) -> int | None:
        return self._surface_alpha

    def lock(self) -> None:
        pass

    def unlock(self) -> None:
        pass

    # pixels --------------------------------------------------------------
    def set_at(self, pos: Sequence[int], colour: Any) -> None:
        x, y = int(pos[0]), int(pos[1])
        if 0 <= x < self._w and 0 <= y < self._h:
            self._ver += 1
            r, g, b, a = _rgb(colour)
            self.rgb[y, x] = (r, g, b)
            if self.alpha is not None:
                self.alpha[y, x] = a

    def get_at(self, pos: Sequence[int]) -> tuple[int, int, int, int]:
        x, y = int(pos[0]), int(pos[1])
        r, g, b = (int(v) for v in self.rgb[y, x])
        a = 255 if self.alpha is None else int(self.alpha[y, x])
        return (r, g, b, a)

    def _clip(self, x: int, y: int, w: int, h: int) -> tuple[int, int, int, int]:
        x0 = x if x > 0 else 0
        y0 = y if y > 0 else 0
        x1 = x + w if x + w < self._w else self._w
        y1 = y + h if y + h < self._h else self._h
        return x0, y0, x1, y1

    def fill(self, colour: Any, rect: Any = None, special_flags: int = 0) -> Rect:
        if rect is None:
            x, y, w, h = 0, 0, self._w, self._h
        elif type(rect) is tuple and len(rect) == 4:
            x, y, w, h = rect
        else:
            x, y, w, h = _as_rect(rect)
        x0 = x if x > 0 else 0
        y0 = y if y > 0 else 0
        x1 = x + w if x + w < self._w else self._w
        y1 = y + h if y + h < self._h else self._h
        if x1 <= x0 or y1 <= y0:
            return _rect(x, y, 0, 0)
        r, g, b, a = _rgb(colour)
        self._ver += 1
        region = self.rgb[y0:y1, x0:x1]
        if special_flags == BLEND_RGB_ADD:
            region[...] = np.minimum(region.astype(np.uint16) + (r, g, b), 255)
        elif special_flags == BLEND_RGB_MULT:
            region[...] = (region.astype(np.uint16) * (r, g, b) + 255) >> 8
        else:
            region[...] = _fill_value(r, g, b, x1 - x0)
            if self.alpha is not None:
                self.alpha[y0:y1, x0:x1] = a
        return _rect(x0, y0, x1 - x0, y1 - y0)

    def blit(self, source: "Surface", dest: Any, area: Any = None,
             special_flags: int = 0) -> Rect:
        if type(dest) is tuple:
            dx, dy = dest[0], dest[1]
        elif isinstance(dest, Rect):
            dx, dy = dest.x, dest.y
        else:
            dx, dy = int(dest[0]), int(dest[1])
        sx, sy, sw, sh = 0, 0, source._w, source._h
        if area is not None:
            ax, ay, aw, ah = _as_rect(area)
            # clip the area to the source
            ax0, ay0 = max(0, ax), max(0, ay)
            ax1, ay1 = min(sw, ax + aw), min(sh, ay + ah)
            dx += ax0 - ax
            dy += ay0 - ay
            sx, sy, sw, sh = ax0, ay0, max(0, ax1 - ax0), max(0, ay1 - ay0)
        # clip to the destination
        x0 = dx if dx > 0 else 0
        y0 = dy if dy > 0 else 0
        x1 = dx + sw if dx + sw < self._w else self._w
        y1 = dy + sh if dy + sh < self._h else self._h
        if x1 <= x0 or y1 <= y0:
            return _rect(dx, dy, 0, 0)
        sx += x0 - dx
        sy += y0 - dy
        w, h = x1 - x0, y1 - y0
        self._ver += 1
        src = source.rgb[sy:sy + h, sx:sx + w]
        dst = self.rgb[y0:y1, x0:x1]
        if special_flags == BLEND_RGB_MULT:
            dst[...] = (dst.astype(np.uint16) * src + 255) >> 8
            return _rect(x0, y0, w, h)
        if special_flags == BLEND_RGB_ADD:
            dst[...] = np.minimum(dst.astype(np.uint16) + src, 255)
            return _rect(x0, y0, w, h)
        if (source._colorkey is not None and source.alpha is None
                and source._surface_alpha in (None, 255)
                and self.alpha is None):
            # The hot path: a keyed glyph or tile onto an opaque surface.
            mask = source._key_mask()[sy:sy + h, sx:sx + w]
            np.copyto(dst, src, where=mask[..., None])
            return _rect(x0, y0, w, h)
        if (source._colorkey is None and source.alpha is None
                and source._surface_alpha in (None, 255)
                and self.alpha is None):
            dst[...] = src
            return _rect(x0, y0, w, h)
        mask_: npt.NDArray[Any] | None = None
        if source._colorkey is not None:
            mask_ = source._key_mask()[sy:sy + h, sx:sx + w]
        if source.alpha is not None:
            a = source.alpha[sy:sy + h, sx:sx + w].astype(np.uint16)
            if source._surface_alpha is not None:
                a = (a * source._surface_alpha) // 255
            if mask_ is not None:
                a = np.where(mask_, a, 0)
            a3 = a[..., None]
            blended = (src.astype(np.int32) * a3
                       + dst.astype(np.int32) * (255 - a3)) // 255
            dst[...] = blended.astype(np.uint8)
        elif source._surface_alpha is not None and source._surface_alpha < 255:
            sa = source._surface_alpha
            blended = (src.astype(np.int32) * sa
                       + dst.astype(np.int32) * (255 - sa)) // 255
            if mask_ is not None:
                blended = np.where(mask_[..., None], blended, dst)
            dst[...] = blended.astype(np.uint8)
        elif mask_ is not None:
            np.copyto(dst, src, where=mask_[..., None])
        else:
            dst[...] = src
        if self.alpha is not None:
            da = self.alpha[y0:y1, x0:x1]
            if source.alpha is not None:
                da[...] = np.maximum(da, source.alpha[sy:sy + h, sx:sx + w])
            elif mask_ is not None:
                da[mask_] = 255
            else:
                da[...] = 255
        return _rect(x0, y0, w, h)

    def blits(self, seq: Any, doreturn: Any = 1) -> list[Rect] | None:
        out = [self.blit(*item) for item in seq]
        return out if doreturn else None


# --------------------------------------------------------------------------
# submodules
# --------------------------------------------------------------------------


def _scale_index(src_len: int, dst_len: int) -> npt.NDArray[Any]:
    """Which source pixel each destination pixel samples, as pygame-ce does.

    pygame-ce hands nearest-neighbour scaling to SDL's soft stretch, which
    samples pixel centres in 16.16 fixed point: ``inc = (src << 16) // dst``,
    starting at ``inc // 2``. Checked against pygame-ce 2.5.7 / SDL 2.32.10
    for every destination length 1..1299 from sources of 8, 64, 200, 264,
    320 and 384, both axes: identical.
    """
    inc = (src_len << 16) // dst_len
    return (inc // 2 + np.arange(dst_len, dtype=np.int64) * inc) >> 16


def _scale(surface: Surface, size: Sequence[int],
           dest_surface: Surface | None = None) -> Surface:
    w, h = int(size[0]), int(size[1])
    out = dest_surface if dest_surface is not None else Surface((w, h))
    if w == 0 or h == 0:
        return out
    if (w, h) == surface.get_size():
        # The same size: every pixel samples itself (`_scale_index` is the
        # identity), so it is a plain copy. The CRT path scales the lit
        # canvas to its own size on every frame when the window is at 1x.
        out.rgb[...] = surface.rgb
        out._ver += 1
        if surface.alpha is not None:
            out.alpha = surface.alpha.copy()
    else:
        ys = _scale_index(surface.get_height(), h)
        xs = _scale_index(surface.get_width(), w)
        out.rgb[...] = surface.rgb[ys][:, xs]
        out._ver += 1
        if surface.alpha is not None:
            out.alpha = surface.alpha[ys][:, xs].copy()
    out._colorkey = surface._colorkey
    return out


def _draw_rect(surface: Surface, colour: Any, rect: Any, width: int = 0,
               *_: Any, **__: Any) -> Rect:
    x, y, w, h = _as_rect(rect)
    if w <= 0 or h <= 0:
        return Rect(x, y, 0, 0)
    if width <= 0:
        return surface.fill(colour, (x, y, w, h))
    t = width
    surface.fill(colour, (x, y, w, t))
    surface.fill(colour, (x, y + h - t, w, t))
    surface.fill(colour, (x, y, t, h))
    surface.fill(colour, (x + w - t, y, t, h))
    return Rect(x, y, w, h)


class _Font:
    """`SysFont` stand-in. The renderer only falls back to SysFont for text
    the ROM charset cannot draw; the parity test fails if any screen does."""

    def __init__(self, size: int) -> None:
        self._size = max(1, int(size))

    def size(self, text: str) -> tuple[int, int]:
        return (len(text) * max(1, self._size // 2), self._size)

    def render(self, text: str, antialias: bool, colour: Any,
               background: Any = None) -> Surface:
        s = Surface(self.size(text) if text else (1, self._size))
        if background is not None:
            s.fill(background)
        else:
            s.set_colorkey((0, 0, 0))
        return s

    def get_linesize(self) -> int:
        return self._size


class _Event:
    def __init__(self, type: int = 0, dict: Any = None, **kw: Any) -> None:
        self.type = type
        self.__dict__.update(dict or {})
        self.__dict__.update(kw)

    def __getattr__(self, name: str) -> Any:   # fields vary by event type
        raise AttributeError(name)


#: Events the host has posted and `pygame.event.get` has not yet drained.
#: The host (the phone's UI thread) appends and the game loop drains; a
#: deque's append and popleft are atomic, so no lock is needed.
_EVENTS: deque[_Event] = deque()


def post(event: _Event) -> bool:
    """Queue one event for the next `pygame.event.get` (`pygame.event.post`)."""
    _EVENTS.append(event)
    return True


#: What the last `pygame.event.get` returned: exactly the events the
#: renderer saw that pass, for the recorder (`render/trace.py`).
last_drained: list[_Event] = []


def _drain(*_: Any, **__: Any) -> list[_Event]:
    global last_drained
    out: list[_Event] = []
    while _EVENTS:
        out.append(_EVENTS.popleft())
    last_drained = out
    return out


def key_name(key: int) -> str | None:
    """The ``name`` a `key_event` was made from, or None."""
    for name, value in _KEYS.items():
        if value == key:
            return name[2:]
    return None


def key_event(name: str, mod: int = KMOD_NONE) -> _Event:
    """A `KEYDOWN` for ``K_<name>``, as SDL delivers a key press."""
    return _Event(KEYDOWN, key=_key_constant(f"K_{name}"), mod=mod,
                  unicode="", scancode=0)


def resize_event(width: int, height: int) -> _Event:
    """A `VIDEORESIZE`, as SDL delivers a window resize."""
    return _Event(VIDEORESIZE, w=int(width), h=int(height),
                  size=(int(width), int(height)))


def click_event(pos: tuple[int, int], button: int = 1) -> _Event:
    """A `MOUSEBUTTONDOWN` at a window position, as SDL delivers a click."""
    return _Event(MOUSEBUTTONDOWN, pos=(int(pos[0]), int(pos[1])), button=button)


class VirtualJoystick:
    """A joystick the host moves: one hat and a row of buttons.

    The renderer opens it as it opens a real pad (`pygame.joystick.
    Joystick(0)`) and polls it once a frame, so a held direction repeats by
    the renderer's own rule. `pulse` presses a button for exactly one poll:
    the renderer reads `get_numbuttons` once at the start of each poll, and
    that call is what moves a waiting pulse in and the previous one out.
    """

    BUTTONS = 8

    def __init__(self) -> None:
        self._hat = (0, 0)
        self._held: set[int] = set()
        self._pulse_next: set[int] = set()
        self._pulse_now: set[int] = set()
        #: The hat as the renderer last read it (the host may move it again
        #: before the pass ends), for the recorder.
        self.seen_hat = (0, 0)
        self._held_now: frozenset[int] = frozenset()

    # --- the host's side ---------------------------------------------------
    def set_direction(self, dx: int, dy: int) -> None:
        """Screen direction: dx -1 left / +1 right, dy -1 up / +1 down."""
        self._hat = (max(-1, min(1, int(dx))), -max(-1, min(1, int(dy))))

    def set_button(self, button: int, down: bool) -> None:
        (self._held.add if down else self._held.discard)(button)

    def pulse(self, button: int) -> None:
        self._pulse_next.add(button)

    # --- pygame.joystick.Joystick ------------------------------------------
    def init(self) -> None:
        pass

    def quit(self) -> None:
        pass

    def get_name(self) -> str:
        return "touch stick"

    def get_instance_id(self) -> int:
        return 0

    def get_numhats(self) -> int:
        return 1

    def get_hat(self, _: int) -> tuple[int, int]:
        self.seen_hat = self._hat
        return self.seen_hat  # y-up, as pygame reports a hat

    @property
    def seen_buttons(self) -> frozenset[int]:
        """The buttons down in the renderer's last poll."""
        return frozenset(self._held_now | self._pulse_now)

    def get_numaxes(self) -> int:
        return 0

    def get_axis(self, _: int) -> float:
        return 0.0

    def get_numbuttons(self) -> int:
        self._pulse_now, self._pulse_next = self._pulse_next, set()
        self._held_now = frozenset(self._held)
        return self.BUTTONS

    def get_button(self, button: int) -> bool:
        return button in self._held_now or button in self._pulse_now


_stick: VirtualJoystick | None = None


def attach_joystick() -> VirtualJoystick:
    """Plug in the virtual joystick (once); the renderer sees a hot-plug."""
    global _stick
    if _stick is None:
        _stick = VirtualJoystick()
        post(_Event(JOYDEVICEADDED, device_index=0))
    return _stick


def detach_joystick() -> None:
    global _stick
    if _stick is not None:
        _stick = None
        post(_Event(JOYDEVICEREMOVED, instance_id=0))


def _open_stick(*_: Any) -> VirtualJoystick:
    if _stick is None:
        raise error("no joystick")
    return _stick


class _Display:
    def __init__(self) -> None:
        self.surface: Surface | None = None


_display_state = _Display()
_start = _time.perf_counter()


def _not_available(*_: Any, **__: Any) -> Any:
    raise error("not available in pglite")


def install() -> types.ModuleType:
    """Register this module as `pygame` (and its submodules). Idempotent."""
    existing = sys.modules.get("pygame")
    if existing is not None:
        if getattr(existing, "__pglite__", False):
            return existing
        raise RuntimeError("real pygame is already imported; install() first")
    mod = types.ModuleType("pygame")
    mod.__dict__["__pglite__"] = True
    mod.__dict__["__file__"] = __file__
    for name, value in list(globals().items()):
        if name.isupper() or name in ("Rect", "Surface", "error"):
            setattr(mod, name, value)
    mod.init = lambda *a, **k: (6, 0)                                    # type: ignore[attr-defined]
    mod.quit = lambda *a, **k: None                                      # type: ignore[attr-defined]
    mod.get_init = lambda: True                                          # type: ignore[attr-defined]

    def __getattr__(name: str) -> Any:
        if name.startswith("K_"):
            return _key_constant(name)
        raise AttributeError(name)

    setattr(mod, "__getattr__", __getattr__)

    def sub(_submodule: str, **attrs: Any) -> types.ModuleType:
        m = types.ModuleType(f"pygame.{_submodule}")
        for k, v in attrs.items():
            setattr(m, k, v)
        setattr(mod, _submodule, m)
        sys.modules[f"pygame.{_submodule}"] = m
        return m

    def set_mode(size: Sequence[int] = (0, 0), flags: int = 0, *_: Any, **__: Any) -> Surface:
        w, h = int(size[0]) or 320, int(size[1]) or 200
        _display_state.surface = Surface((w, h))
        return _display_state.surface

    sub("display",
        set_mode=set_mode,
        get_surface=lambda: _display_state.surface,
        flip=lambda: None,
        update=lambda *a: None,
        set_caption=lambda *a: None,
        toggle_fullscreen=lambda: 0,
        init=lambda: None,
        quit=lambda: None,
        get_init=lambda: True)
    sub("transform", scale=_scale, smoothscale=_scale)
    sub("draw", rect=_draw_rect)
    sub("surfarray",
        array3d=lambda s: s.rgb.transpose(1, 0, 2).copy(),
        pixels3d=lambda s: s.rgb.transpose(1, 0, 2),
        make_surface=_make_surface)
    sub("image", load=_not_available)
    sub("font", SysFont=lambda name, size, bold=False, italic=False: _Font(size),
        Font=lambda path, size: _Font(size), init=lambda: None,
        get_init=lambda: True)
    sub("event", get=_drain, post=post, Event=_Event, pump=lambda: None,
        clear=lambda *a, **k: _EVENTS.clear(),
        set_allowed=lambda *a: None, set_blocked=lambda *a: None)
    sub("mouse", set_visible=lambda v: 1, get_pos=lambda: (0, 0))
    sub("key", name=lambda k: "", get_mods=lambda: 0,
        get_pressed=lambda: _NoKeys())
    sub("time", get_ticks=lambda: int((_time.perf_counter() - _start) * 1000))

    sub("joystick", init=lambda: None,
        get_count=lambda: 0 if _stick is None else 1,
        Joystick=_open_stick, JoystickType=VirtualJoystick, quit=lambda: None)
    music = types.SimpleNamespace(
        load=_not_available, play=lambda *a, **k: None,
        queue=lambda *a, **k: None, stop=lambda: None,
        get_busy=lambda: False, set_volume=lambda v: None)
    sub("mixer", pre_init=lambda *a, **k: None, init=lambda *a, **k: None,
        get_init=lambda: None, quit=lambda: None, Sound=_not_available,
        get_busy=lambda: False, music=music)
    sys.modules["pygame"] = mod
    return mod


def enable_mixer() -> None:
    """Give the installed module a working `pygame.mixer`
    (:mod:`render.pglite_mixer`) in place of the silent stub.

    Opt-in, because a mixer nobody pulls from only wastes the work of
    rendering effects: the phone turns it on and plays what `pull` returns.
    """
    from alien_remake.render import pglite_mixer
    mod = sys.modules.get("pygame")
    if mod is None or not getattr(mod, "__pglite__", False):
        raise RuntimeError("install() pglite first")
    setattr(pglite_mixer, "error", error)   # `except pygame.error` must catch
    setattr(mod, "mixer", pglite_mixer)
    sys.modules["pygame.mixer"] = pglite_mixer


class _NoKeys:
    def __getitem__(self, _: int) -> bool:
        return False


def _make_surface(array: npt.NDArray[Any]) -> Surface:
    a = np.asarray(array)
    s = Surface((a.shape[0], a.shape[1]))
    s.rgb[...] = a.transpose(1, 0, 2)[..., :3]
    return s
