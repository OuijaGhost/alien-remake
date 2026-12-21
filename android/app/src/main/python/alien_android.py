"""The Python half of the Android proof of concept.

Kotlin calls the functions at the bottom of this module through Chaquopy. The
game itself is not here: this runs the project's own app loop
(:func:`alien_remake.app.run_app`) and :class:`~alien_remake.core.flow.GameFlow`
unchanged, on a Python thread, with :class:`AndroidBackend` standing in for the
pygame renderer. The title is drawn by :mod:`alien_remake.render.indexed` and
its music is the game's own player, emulated live by
:class:`alien_remake.audio.intro.IntroStream`.

**Proof scope.** Only the title screen is drawn. Any other screen shows a black
field and its name in the HUD; a tap there goes back to the title so the test
can be repeated. That loop-back is test scaffolding, not game behaviour.
"""

from __future__ import annotations

import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

from alien_remake.app import run_app
from alien_remake.audio.intro import JIFFY_HZ, IntroStream
from alien_remake.core.flow import GameFlow, InputEvent, Screen
from alien_remake.render import c64
from alien_remake.render.indexed import IndexedFrame, IndexedRenderer
from alien_remake.render.tiles import load as load_tiles
from alientools import cli


class AndroidBackend:
    """:class:`alien_remake.app.AppRenderer` for a phone: frames out, taps in."""

    def __init__(self, renderer: IndexedRenderer) -> None:
        self._renderer = renderer
        self._frame = IndexedFrame()
        self._lock = threading.Lock()
        self._events: list[InputEvent] = []
        self._latest: bytes | None = None
        self._seq = 0
        self._quit = False
        self.stress = False
        self.screen_name = ""
        self.border = c64.BLACK
        self._draw_ms: deque[float] = deque(maxlen=60)
        self._frame_at: deque[float] = deque(maxlen=61)

    # --- input, from the UI thread ---------------------------------------
    def push(self, event: InputEvent) -> None:
        with self._lock:
            self._events.append(event)

    # --- AppRenderer -----------------------------------------------------
    def poll_input(self, screen: Screen) -> list[InputEvent]:
        with self._lock:
            events, self._events = self._events, []
        return events

    def poll_orders(self) -> list:  # type: ignore[type-arg]
        return []

    def poll_special_options(self) -> list:  # type: ignore[type-arg]
        return []

    def draw(self, flow: GameFlow) -> None:
        t0 = time.perf_counter()
        frame = self._frame
        if flow.screen is Screen.TITLE:
            self._renderer.draw_title(frame, flow.title_letters_shown)
        else:
            frame.pixels.fill(c64.BLACK)
            frame.border = c64.BLACK
        if self.stress:
            self._renderer.draw_cells(frame, self._seq)
        data = frame.tobytes()
        t1 = time.perf_counter()
        with self._lock:
            self._latest = data
            self._seq += 1
            self.border = frame.border
            self.screen_name = flow.screen.name
            self._draw_ms.append((t1 - t0) * 1000.0)
            self._frame_at.append(t1)

    def play_sound_cues(self, state: object) -> tuple[str, ...]:
        return ()

    def idle(self, seconds: float) -> None:
        time.sleep(seconds)

    def should_quit(self) -> bool:
        return self._quit

    def close(self) -> None:
        self._quit = True

    # --- for the host ------------------------------------------------------
    def take(self, last_seq: int) -> "tuple[int, bytes | None, int]":
        """The newest frame if newer than ``last_seq``, with its border colour."""
        with self._lock:
            if self._seq == last_seq:
                return self._seq, None, self.border
            return self._seq, self._latest, self.border

    def loop_fps(self) -> float:
        with self._lock:
            times = list(self._frame_at)
        if len(times) < 2:
            return 0.0
        return (len(times) - 1) / (times[-1] - times[0])

    def draw_ms(self) -> float:
        with self._lock:
            ms = list(self._draw_ms)
        return sum(ms) / len(ms) if ms else 0.0


_backend: AndroidBackend | None = None
_flow: GameFlow | None = None
_error: str | None = None
_music: IntroStream | None = None
_music_ratio: deque[float] = deque(maxlen=30)
_underruns = 0


def _find_alien_prg(work: Path, nib: Path) -> Path:
    """ALIEN.prg, decoded from the player's own ``.nib`` on first launch."""
    prg = work / f"{nib.stem}_files" / "ALIEN.prg"
    if not prg.exists():
        code = cli.main(["extract", str(nib), "--out", str(work)])
        if code != 0 or not prg.exists():
            raise RuntimeError(f"could not extract ALIEN.prg from {nib.name}")
    return prg


def _run(flow: GameFlow, backend: AndroidBackend) -> None:
    global _error
    try:
        run_app(flow, backend, frame_hz=30.0)
    except Exception:  # pragma: no cover - reported to the HUD
        _error = traceback.format_exc()


def start(work_dir: str, nib_path: str) -> str:
    """Decode the disk if needed, then start the game loop on its own thread."""
    global _backend, _flow, _music
    # Three Python threads share the GIL here: the game loop, the music
    # emulator (busy ~30% of the time) and the host's frame fetch. CPython's
    # default 5 ms switch interval made the loop and the fetch queue behind
    # the music for most of a frame; 0.5 ms keeps every wait short.
    sys.setswitchinterval(0.0005)
    t0 = time.perf_counter()
    work = Path(work_dir)
    prg = _find_alien_prg(work, Path(nib_path))
    t1 = time.perf_counter()
    tiles = load_tiles(prg)
    _backend = AndroidBackend(IndexedRenderer(tiles))
    _flow = GameFlow()
    _flow.screen = Screen.TITLE
    _music = IntroStream(prg)
    threading.Thread(target=_run, args=(_flow, _backend), daemon=True).start()
    return f"disk {t1 - t0:.2f}s, setup {time.perf_counter() - t1:.2f}s"


def palette() -> list[int]:
    """The Colodore palette as ARGB ints, for the host's index -> colour map."""
    # Signed, as a Java int holds it: opaque alpha sets the sign bit.
    return [((0xFF << 24) | (r << 16) | (g << 8) | b) - (1 << 32) for r, g, b in c64.PALETTE]


def take_frame(last_seq: int) -> "tuple[int, bytes | None, int]":
    assert _backend is not None
    return _backend.take(last_seq)


def border() -> int:
    return _backend.border if _backend is not None else c64.BLACK


def tap() -> None:
    """One finger: the title card's skip (`ABANDON`, Escape on the desktop)."""
    if _backend is None or _flow is None:
        return
    if _flow.screen is Screen.TITLE:
        _backend.push(InputEvent.ABANDON)
    else:
        # Test scaffolding, not the game: go back and run the title again.
        _flow._screen_ticks = 0
        _flow.screen = Screen.TITLE


def toggle_stress() -> bool:
    """Two fingers: add a full 1000-cell redraw to every frame (measuring)."""
    if _backend is None:
        return False
    _backend.stress = not _backend.stress
    return _backend.stress


def music_chunk(jiffies: int) -> bytes:
    """The next ``jiffies`` of the title tune, emulated now, as 16-bit PCM."""
    assert _music is not None
    t0 = time.perf_counter()
    for _ in range(jiffies):
        _music.step()
    data = _music.take_pcm16()
    spent = time.perf_counter() - t0
    if spent > 0:
        _music_ratio.append((jiffies / JIFFY_HZ) / spent)
    return data


def note_underruns(count: int) -> None:
    """The AudioTrack's underrun count, for the HUD."""
    global _underruns
    _underruns = count


def music_rate() -> int:
    assert _music is not None
    return _music.sample_rate


def stats() -> str:
    if _error:
        return _error
    if _backend is None:
        return "starting"
    ratio = sum(_music_ratio) / len(_music_ratio) if _music_ratio else 0.0
    return (
        f"{_backend.screen_name}  loop {_backend.loop_fps():.1f} fps  "
        f"draw {_backend.draw_ms():.2f} ms  music x{ratio:.1f} realtime"
        f"  underruns {_underruns}"
        f"{'  STRESS' if _backend.stress else ''}"
    )
