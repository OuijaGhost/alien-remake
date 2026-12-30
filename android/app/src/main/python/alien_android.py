"""The Python half of the Android proof of concept.

Kotlin calls the functions at the bottom of this module through Chaquopy. The
game itself is not here: this runs the project's own app loop
(:func:`alien_remake.app.run_app`) and :class:`~alien_remake.core.flow.GameFlow`
unchanged, on a Python thread, with :class:`AndroidBackend` standing in for the
window. Every screen is drawn by the desktop's own
:class:`~alien_remake.render.pygame_app.PygameRenderer`, running on
:mod:`alien_remake.render.pglite` (a numpy stand-in for pygame, proven
pixel-identical by ``tests/test_pglite_parity.py``); this backend only takes
its 320x200 field and border after each draw. The title music is the game's
own player, emulated live by :class:`alien_remake.audio.intro.IntroStream`.

**Input is the desktop's.** Touches are posted as the SDL events a desktop
player produces (:mod:`alien_remake.render.touch`), and the renderer's own
``poll_input`` reads them, so the pointer gate, hit-testing and repeat are the
desktop's code. A tap on the picture is a left click there (UPDATED only).
"""

from __future__ import annotations

import os
import sys
import numpy as np
import threading
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Any

from alien_remake.render import pglite, pglite_mixer

pglite.install()  # before anything imports pygame
pglite.enable_mixer()  # the game gets a mixer; the host mixes (`SfxMixer.kt`)

from alien_remake.app import run_app  # noqa: E402
from alien_remake.audio import sfx  # noqa: E402
from alien_remake.audio.intro import JIFFY_HZ, IntroLoop  # noqa: E402
from alien_remake import assets, resume, settings  # noqa: E402
from alien_remake.__main__ import (  # noqa: E402
    _build_parser, current_options_of,
)
from alien_remake.core import options as options_module  # noqa: E402
from alien_remake.core.flow import (  # noqa: E402
    GameFlow, InputEvent, Screen,
)
from alien_remake.render.pygame_app import PygameRenderer  # noqa: E402
from alien_remake.render.crt import preset as crt_preset  # noqa: E402
from alien_remake.render.tiles import load as load_tiles  # noqa: E402
from alien_remake.render.touch import TouchInput  # noqa: E402
from alien_remake.render.trace import Recorder  # noqa: E402
from alien_remake.session import build_flow  # noqa: E402
from alientools import cli  # noqa: E402


def _argb(rgb: "tuple[int, int, int]") -> int:
    """An opaque colour as a signed Java int."""
    r, g, b = (int(v) for v in rgb)
    return ((0xFF << 24) | (r << 16) | (g << 8) | b) - (1 << 32)


class AndroidBackend:
    """:class:`alien_remake.app.AppRenderer` for a phone: frames out, taps in."""

    def __init__(self, renderer: PygameRenderer) -> None:
        self._renderer = renderer
        self._lock = threading.Lock()
        self._events: list[InputEvent] = []
        self._latest: bytes | None = None
        self._seq = 0
        self._quit = False
        self.screen_name = ""
        self.strip = ""
        #: The frame's width and height, and where the 320x200 field is in it.
        self.shape = (384, 264, 32, 32)
        self.cursor_moves = 0
        #: Set for a recorded session (`_traced_flow`).
        self.recorder: Recorder | None = None
        # --- lifecycle (boxes L2/L3) ---
        #: Where the running game is saved when the app leaves the foreground.
        self.resume_path: Path | None = None
        self.flow: GameFlow | None = None
        self._want_pause = False
        self._parked = threading.Event()     # the loop is stopped and saved
        self._go = threading.Event()         # the app is in front again
        self._go.set()
        self._paused_for = 0.0               # seconds spent parked, in all
        self.saves = 0
        #: Test hook (box S2): fire an effect every second.
        #: The host's `FrameSink`: each finished frame is handed to it from
        #: this thread, so the host's draw thread never calls Python.
        self.frame_sink: Any = None
        self._rgba: Any = None
        self._pushed: Any = None            # the window as last sent
        self._pushed_meta: Any = None
        self.frames_skipped = 0
        self._stats_at = 0.0
        self._prof: Any = None
        self._music_wanted: "bool | None" = None
        self._prof_left = 0
        self.sfx_stress = False
        self._stress_at = 0.0
        self.stress_fired = 0
        self.border = _argb((0, 0, 0))
        self._draw_ms: deque[float] = deque(maxlen=60)
        self._draw_wall: deque[float] = deque(maxlen=60)
        self._draw_cpu: deque[float] = deque(maxlen=60)
        self._frame_at: deque[float] = deque(maxlen=61)

    # --- input, from the UI thread ---------------------------------------
    def push(self, event: InputEvent) -> None:
        with self._lock:
            self._events.append(event)

    # --- lifecycle, from the UI thread ------------------------------------
    def pause(self, timeout: float = 2.0) -> bool:
        """The app is leaving the foreground: stop the game where it is and
        save it. Returns once the loop has parked (or ``timeout`` passed).

        Android may kill a background app without another word, so the save
        has to be on disk before `onPause` returns. The loop parks between
        passes, so what is saved is a state the game actually reached.
        """
        self._parked.clear()
        self._go.clear()
        self._want_pause = True
        return self._parked.wait(timeout)

    def resume(self) -> None:
        self._want_pause = False
        self._go.set()

    def _park(self) -> None:
        """On the loop thread, at the top of a pass: save, then wait."""
        t0 = time.perf_counter()
        if self.resume_path is not None and self.flow is not None:
            try:
                resume.save(self.resume_path, self.flow, self._renderer)
                self.saves += 1
            except Exception:  # pragma: no cover - a failed save must not stop play
                traceback.print_exc()
        self._parked.set()
        self._go.wait()
        # Game time does not pass while parked: the loop's clock leaves the
        # gap out, so no tick, countdown or freeze sees it.
        self._paused_for += time.perf_counter() - t0

    def _now(self) -> float:
        return time.perf_counter() - self._paused_for

    # --- AppRenderer -----------------------------------------------------
    def poll_input(self, screen: Screen) -> list[InputEvent]:
        """The desktop's own `poll_input` (it drains the touches pglite holds),
        then any events the debug test hook pushed."""
        if self._want_pause:
            self._park()
        menu = self._renderer._menu
        before = menu.cursor if menu is not None else None
        events = self._renderer.poll_input(screen)
        if menu is not None and menu.cursor != before:
            self.cursor_moves += 1   # for the HUD: measures the stick's repeat
        with self._lock:
            extra, self._events = self._events, []
        if self.recorder is not None:
            self.recorder.polled(self._renderer, extra)
        return events + extra

    def clock(self) -> float:
        """The app loop's clock (recorded, in a recorded session)."""
        if self.recorder is not None:
            return self.recorder.clock()
        return self._now()

    def poll_skip_turn(self) -> bool:
        return self._renderer.poll_skip_turn()

    def select_crew(self, crew_id: str) -> None:
        self._renderer.select_crew(crew_id)

    def poll_orders(self) -> list:  # type: ignore[type-arg]
        return self._renderer.poll_orders()

    def poll_special_options(self) -> list:  # type: ignore[type-arg]
        return self._renderer.poll_special_options()

    def draw(self, flow: GameFlow) -> None:
        t0 = time.perf_counter()
        c0 = time.thread_time()
        r = self._renderer
        if self._prof_left > 0 and self._prof is not None:
            # Test hook (`draw_profile`): this pass's draw under cProfile.
            self._prof.enable()
            r.draw(flow)
            self._prof.disable()
            self._prof_left -= 1
        else:
            r.draw(flow)
        # How long the renderer's draw took on the clock against how much of
        # that this thread was actually running. The rest it spent waiting,
        # which in a draw (no sleeps, no I/O) means waiting for the
        # interpreter lock another thread's Python call was holding.
        self._draw_wall.append((time.perf_counter() - t0) * 1000.0)
        self._draw_cpu.append((time.thread_time() - c0) * 1000.0)
        # The renderer's window: the whole screen at C64 resolution once the
        # phone has said how big it is - border, field, and the CRT chain when
        # the options screen has it on - presented by the desktop's own code.
        window = r._window
        # Pulled frames (no sink) are RGB, row-major.
        data = window.rgb.tobytes() if self.frame_sink is None else None
        field = r.field_rect()
        shape = (window.get_width(), window.get_height(), field.x, field.y)
        border = _argb(r._last_border)
        if self.recorder is not None:
            self.recorder.drawn(flow, r)
        if self.sfx_stress and t0 - self._stress_at >= 1.0:
            # Box S2's load: an effect started every second, through the
            # renderer's own clips, on top of whatever the game plays.
            self._stress_at = t0
            names = [n for n in sfx.EFFECTS if n != "heartbeat"]
            clip = r._sound(names[self.stress_fired % len(names)])
            if clip is not None:
                clip.play()  # type: ignore[attr-defined]
                self.stress_fired += 1
        strip = _touch.strip_keys(flow) if _touch is not None else ""
        sink = self.frame_sink
        rgb = window.rgb
        meta = (shape, border, strip)
        if (sink is not None and meta == self._pushed_meta
                and self._pushed is not None
                and self._pushed.shape == rgb.shape
                and np.array_equal(self._pushed, rgb)):
            # The same picture as the last one sent: nothing to send, and the
            # host has nothing to redraw. (The simulation ticks 7.9 times a
            # second and most screens stand still between ticks. With the CRT
            # look on the tube's noise makes every frame new, so this never
            # holds a moving tube back.)
            self.frames_skipped += 1
            sink = None
        elif sink is not None:
            self._pushed = rgb.copy()
            self._pushed_meta = meta
        if sink is not None:
            # R, G, B, A: the byte order of Android's ARGB_8888 bitmap, so
            # the host copies it in whole. A channel at a time (see
            # `pglite._fill_value` for why that is the fast way).
            buf = self._rgba
            if buf is None or buf.shape[:2] != rgb.shape[:2]:
                buf = self._rgba = np.full((*rgb.shape[:2], 4), 255, dtype=np.uint8)
            buf[:, :, 0] = rgb[:, :, 0]
            buf[:, :, 1] = rgb[:, :, 1]
            buf[:, :, 2] = rgb[:, :, 2]
            sink.frame(buf.tobytes(), shape[0], shape[1], shape[2], shape[3],
                       border, strip)

        if self.frame_sink is not None:
            # Tell the host's music thread when the tune starts or stops being
            # wanted, so it does not have to ask (`music_chunk`) to find out.
            wanted = flow.screen in PygameRenderer._INTRO_MUSIC_SCREENS
            if wanted != self._music_wanted:
                self._music_wanted = wanted
                self.frame_sink.music(wanted)
        if self.frame_sink is not None and t0 - self._stats_at >= 0.5:
            self._stats_at = t0
            self.frame_sink.stats(_stats_line())
        t1 = time.perf_counter()
        with self._lock:
            self._latest = data
            self._seq += 1
            self.border = border
            self.shape = shape
            self.strip = strip
            self.screen_name = flow.screen.name
            self._draw_ms.append((t1 - t0) * 1000.0)
            self._frame_at.append(t1)

    def play_sound_cues(self, state: object) -> object:
        return self._renderer.play_sound_cues(state)  # type: ignore[arg-type]

    def idle(self, seconds: float) -> None:
        time.sleep(seconds)

    def should_quit(self) -> bool:
        return self._quit

    def close(self) -> None:
        self._quit = True

    # --- for the host ------------------------------------------------------
    def take(self, last_seq: int) -> "tuple[Any, ...]":
        """The newest frame if newer than ``last_seq``, with its border
        colour, the key strip for the screen it shows, and its shape: width,
        height, and the field's x and y inside it."""
        with self._lock:
            if self._seq == last_seq:
                return (self._seq, None, self.border, self.strip, *self.shape)
            return (self._seq, self._latest, self.border, self.strip,
                    *self.shape)

    def loop_fps(self) -> float:
        with self._lock:
            times = list(self._frame_at)
        if len(times) < 2:
            return 0.0
        return (len(times) - 1) / (times[-1] - times[0])

    def draw_split(self) -> "tuple[float, float]":
        """Mean ms of the renderer's draw: on this thread's CPU, and waiting."""
        with self._lock:
            wall, cpu = list(self._draw_wall), list(self._draw_cpu)
        if not wall:
            return 0.0, 0.0
        w, c = sum(wall) / len(wall), sum(cpu) / len(cpu)
        return c, max(0.0, w - c)

    def draw_ms(self) -> float:
        with self._lock:
            ms = list(self._draw_ms)
        return sum(ms) / len(ms) if ms else 0.0


#: Every label the on-screen controls show, in the game's own charset.
LABELS = ("1", "2", "3", "4", "5", "Q", "Y", "N", "K", "fire", "back")
_labels: "dict[str, tuple[int, int, bytes] | None]" = {}
_report = ""
_backend: AndroidBackend | None = None
_touch: TouchInput | None = None
_flow: GameFlow | None = None
_error: str | None = None
_music: IntroLoop | None = None
_music_on = False
_music_ratio: deque[float] = deque(maxlen=30)
_underruns = 0


def _find_alien_prg(work: Path, nib: Path) -> Path:
    """ALIEN.prg, decoded from the player's own ``.nib`` on first launch."""
    prg = work / assets.FILES_DIR / "ALIEN.prg"
    if not prg.exists():
        code = cli.main(["extract", str(nib), "--out", str(work),
                         "--name", assets.DISK_NAME])
        if code != 0 or not prg.exists():
            raise RuntimeError(f"could not extract ALIEN.prg from {nib.name}")
    return prg


def _run(flow: GameFlow, backend: AndroidBackend) -> None:
    global _error
    try:
        run_app(flow, backend, frame_hz=30.0, now=backend.clock)
    except Exception:  # pragma: no cover - reported to the HUD
        _error = traceback.format_exc()
        if backend.frame_sink is not None:
            backend.frame_sink.stats(_error)   # nobody is left to push it


def _launch_options() -> "tuple[dict[str, str], bool]":
    """The settings file read as the desktop reads it, and whether this is
    the first launch (the edition question). Same parser, same file format,
    same `settings.apply` and `settings.is_first_run`."""
    parser = _build_parser()
    defaults = vars(parser.parse_args([]))
    args = parser.parse_args([])
    stored = settings.load()
    if stored:
        settings.apply(args, defaults, stored)
    return current_options_of(args), settings.is_first_run(args, defaults)


def _new_flow(renderer: PygameRenderer, work: Path) -> GameFlow:
    """A `GameFlow` wired as the desktop's `__main__.main` wires it
    (`alien_remake.session.build_flow`): started from the saved settings, and
    a saved options change written back to the settings file.

    **The CRT look starts off on the phone, once** (box B1, the owner's
    decision). Measured on the Pixel its chain fits the frame on a typical
    frame and misses it on the slow ones, so a preset that turns it on
    (UPDATED's `subtle`) is not allowed to do so unasked: the first values
    this install saves, and any it already had, get ``crt = off``, and a
    marker file records that it was done. After that the options screen's CRT
    row is obeyed like any other.
    """
    marker = work / "data" / "crt-default-applied"
    current, first_run = _launch_options()
    if not first_run and not marker.exists():
        current = {**current, "crt": "off"}
        settings.save(current)
        marker.write_text("crt set off once; the options screen decides from here\n")

    made: "list[GameFlow]" = []

    def save(values: "dict[str, str]") -> None:
        if not marker.exists():
            values["crt"] = "off"
            made[0].options.values["crt"] = "off"    # what the screen shows
            renderer.set_crt(crt_preset("off"))
            marker.write_text("crt set off once; the options screen decides from here\n")
        settings.save(values)

    made.append(build_flow(renderer, current, first_run=first_run, save=save))
    return made[0]


def _traced_flow(renderer: PygameRenderer, work: Path, seed: int,
                 profile_name: str) -> "tuple[GameFlow, Recorder]":
    """Test hook (box P5): a fresh flow on a preset with a seeded simulation,
    every pass recorded to ``out/trace.jsonl`` for the desktop to replay
    (`alien_remake.render.trace`). Saves nothing to the settings file."""
    model = GameFlow().options
    model.apply_profile(profile_name)
    values = dict(model.values)
    flow = build_flow(renderer, values, seed=seed)
    (work / "out").mkdir(parents=True, exist_ok=True)
    out = open(work / "out" / "trace.jsonl", "w", encoding="utf-8")
    assert _backend is not None
    return flow, Recorder(out, _backend._now, seed=seed, options=values)


def sfx_selftest(java_mixer: Any) -> str:
    """Debug builds: the Kotlin mixer against the numpy one, on this device.

    The same clips and the same play/stop calls go through
    `render.pglite_mixer` twice, once mixed in numpy and once handed to
    ``java_mixer`` (a spare `SfxMixer`); every pulled chunk must be the same
    bytes. Covers what the game uses: several voices at once, a clip played
    twice over, a loop stopped part-way, a clip running out mid-chunk, a
    reduced volume, and sums that clip at 16 bits. Run before the game loop
    starts, so nothing else is using the mixer.
    """
    import numpy as np
    rate = sfx.EXPORT_SAMPLE_RATE

    def clip(samples: Any) -> pglite_mixer.Sound:
        return pglite_mixer.Sound(
            buffer=np.asarray(samples, dtype="<i2").tobytes())

    def run(pull: Any) -> "list[bytes]":
        pglite_mixer.init(frequency=rate, size=-16, channels=1)
        ramp = clip(np.arange(-3000, 3000, 7))
        loud = clip(np.full(700, 30000))
        low = clip(np.full(900, -30000))
        odd = clip(np.array([1000, -1000, 3, -3, 77, -77] * 50))
        odd.set_volume(0.5)
        out: list[bytes] = []
        ramp.play()
        out.append(pull(300))
        loop = ramp.play(loops=-1)
        loud.play()
        loud.play()                      # 60000: clips high
        out.append(pull(500))
        odd.play(loops=1)                # twice over, at half volume
        low.play()
        low.play()                       # -60000: clips low
        out.append(pull(450))
        assert loop is not None
        loop.stop()
        out.append(pull(1200))           # everything runs out inside this
        out.append(pull(64))             # silence
        pglite_mixer.stop()
        return out

    pglite_mixer.quit()
    pglite_mixer.set_sink(None)
    want = run(lambda n: pglite_mixer.pull(n))
    pglite_mixer.quit()
    pglite_mixer.set_sink(java_mixer)
    try:
        got = run(lambda n: bytes(java_mixer.pull(n)))
    finally:
        pglite_mixer.set_sink(None)
        pglite_mixer.quit()
    same = [a == b for a, b in zip(want, got)]
    loudest = max(abs(int(v)) for v in np.frombuffer(b"".join(want), "<i2"))
    return (f"sfx selftest {'ok' if all(same) else 'DIFFERENT ' + str(same)}"
            f" ({sum(len(w) for w in want) // 2} frames, peak {loudest})")


def start(work_dir: str, nib_path: str, trace_seed: int = -1,
          trace_profile: str = "", sfx_sink: Any = None,
          sfx_test: Any = None, frame_sink: Any = None) -> str:
    """Decode the disk if needed, then start the game loop on its own thread.

    ``trace_seed`` >= 0 (debug builds only, from the launch intent) starts a
    seeded, recorded session on ``trace_profile`` instead of the saved one."""
    global _backend, _flow, _music, _touch, _report
    if _backend is not None:
        # The activity was recreated in a process whose game is still running.
        return _report
    # Three Python threads share the GIL here: the game loop, the music
    # emulator (busy ~30% of the time) and the host's frame fetch. CPython's
    # default 5 ms switch interval made the loop and the fetch queue behind
    # the music for most of a frame; 0.5 ms keeps every wait short.
    sys.setswitchinterval(0.0005)
    t0 = time.perf_counter()
    work = Path(work_dir)
    # Everything the game writes goes to the app's private storage: settings
    # and logs (`assets._user_data_dir`, via its override), and anything
    # resolved against the working directory (`out/`).
    os.environ[assets.HOME_VAR] = str(work / "data")
    (work / "data").mkdir(parents=True, exist_ok=True)
    os.chdir(work)
    prg = _find_alien_prg(work, Path(nib_path))
    # The effects, rendered once from the game's own SID writes, exactly as
    # the desktop's `--derive-assets` writes them (DISC-254): synthesising at
    # first use would stall the frame the effect belongs to.
    if assets.find("sfx_airlock.wav") is None:
        sfx.export_all(work / assets.DERIVED_DIR)
    t1 = time.perf_counter()
    tiles = load_tiles(prg)
    renderer = PygameRenderer(scale=1, tiles=tiles, intro_wav=None,
                              reference_dir=work / "no-supplied-art")
    _backend = AndroidBackend(renderer)
    _backend.frame_sink = frame_sink
    _touch = TouchInput(renderer)
    # Rendered here, before the game loop starts, so the UI thread never
    # draws text through the renderer while the loop is using it.
    for text in LABELS:
        _labels[text] = _touch.label(text)
    resumed = False
    if trace_seed >= 0:
        _flow, _backend.recorder = _traced_flow(
            renderer, work, trace_seed, trace_profile or "updated")
    else:
        _flow = _new_flow(renderer, work)
        # A game that was running when the app last left the foreground comes
        # back as it was (`alien_remake.resume`).
        _backend.resume_path = work / "data" / "resume.bin"
        saved = resume.load(_backend.resume_path)
        if saved is not None:
            resume.restore(saved, _flow, renderer)
            resumed = True
    _backend.flow = _flow
    _music = IntroLoop(prg, cache_dir=work / "music")
    _report = f"disk {t1 - t0:.2f}s, setup {time.perf_counter() - t1:.2f}s"
    if sfx_test is not None:
        _report += ", " + sfx_selftest(sfx_test)
    if sfx_sink is not None:
        # From here the effects are mixed by the host (`SfxMixer.kt`).
        pglite_mixer.set_sink(sfx_sink)
    if resumed:
        # Read before the loop thread starts, so it is the state as restored.
        _report += f", resumed {state_digest()}"
    threading.Thread(target=_run, args=(_flow, _backend), daemon=True).start()
    return _report


def pause() -> str:
    """`onPause`: stop the game and save it (see `AndroidBackend.pause`).
    Returns what was saved, for the log."""
    if _backend is None:
        return "not started"
    parked = _backend.pause()
    return f"{'parked' if parked else 'NOT PARKED'} {state_digest()}"


def unpause() -> None:
    """`onResume`: carry on from where `pause` stopped."""
    if _backend is not None:
        _backend.resume()


def sfx_stress(on: bool) -> bool:
    """Test hook (box S2): start an effect every second while ``on``."""
    if _backend is not None:
        _backend.sfx_stress = bool(on)
    return bool(on)


def crt_bench(width: int, height: int, scale: int, frames: int = 90) -> str:
    """Test hook (box B1): what the desktop's CRT chain would cost here.

    Runs `render.crt.CrtProcessor` exactly as the desktop's `_present` does,
    on a canvas the size the phone's screen gives it (the screen divided by
    the picture's scale, so the border goes through the tube too), for each
    preset the options screen offers, while the game keeps running.
    """
    import numpy as np
    from alien_remake.render.crt import CrtProcessor, preset
    size = (-(-width // scale), -(-height // scale))
    rng = np.random.default_rng(1)
    frame = rng.integers(0, 255, (size[0], size[1], 3), dtype=np.uint8)
    out = [f"canvas {size[0]}x{size[1]}"]
    spec = next(s for s in options_module.OPTION_SPECS if s.key == "crt")
    for name in spec.values:
        settings = preset(name)
        if not settings.enabled:
            continue
        proc = CrtProcessor(size, settings)
        times = []
        for _ in range(frames):
            proc.advance(1 / 30)
            t0 = time.perf_counter()
            proc.process(frame)
            times.append((time.perf_counter() - t0) * 1000.0)
        times.sort()
        out.append(f"{name}: median {times[len(times) // 2]:.1f} ms"
                   f" p90 {times[int(len(times) * 0.9)]:.1f} ms")
    return "; ".join(out)


def draw_profile(frames: int = 90, rows: int = 30) -> str:
    """Test hook: where the renderer's draw spends its time on this device.

    The game loop runs its next ``frames`` draws under cProfile; the report
    is the functions that used the most time themselves."""
    import cProfile
    import io
    import pstats
    if _backend is None:
        return "not started"
    prof = cProfile.Profile()
    _backend._prof = prof
    _backend._prof_left = frames
    deadline = time.monotonic() + 30.0
    while _backend._prof_left > 0 and time.monotonic() < deadline:
        time.sleep(0.1)
    _backend._prof_left = 0
    out = io.StringIO()
    pstats.Stats(prof, stream=out).strip_dirs().sort_stats("tottime").print_stats(rows)
    return f"{_backend.screen_name}, {frames} draws\n{out.getvalue()}"


def state_digest() -> str:
    """Test hook: the running game's `GameState` digest and panel."""
    if _backend is None or _flow is None or _flow.sim is None:
        return "no game"
    from alien_remake.render.trace import panel_state, state_digest as digest
    return (f"{_flow.screen.name} tick {_flow.sim.state.tick} {digest(_flow)} "
            f"{panel_state(_backend._renderer)}")


#: Calls into Python from the host's threads, by name, for the read-out: each
#: one takes the interpreter lock from the game loop.
_calls: "dict[str, int]" = {"frame": 0, "stats": 0, "music": 0, "touch": 0}
_calls_at = time.perf_counter()
_calls_rate = ""


def _call_rates() -> str:
    """Calls a second since the last read-out, e.g. ``frame 118 music 10``."""
    global _calls_at, _calls_rate
    now = time.perf_counter()
    span = now - _calls_at
    if span >= 1.0:
        _calls_rate = " ".join(
            f"{name} {count / span:.0f}" for name, count in _calls.items())
        for name in _calls:
            _calls[name] = 0
        _calls_at = now
    return _calls_rate


def take_frame(last_seq: int) -> "tuple[Any, ...]":
    _calls["frame"] += 1
    assert _backend is not None
    return _backend.take(last_seq)


def set_touch_geometry(scale: int, density: float, width: int, height: int) -> int:
    """The picture's integer scale, the screen's px per dp and its size:
    sizes the hit slop for a fingertip and makes the renderer's window the
    whole screen at C64 resolution (`render.touch.TouchInput.set_geometry`)."""
    if _touch is None:
        return 0
    return _touch.set_geometry(scale, density, (width, height))


def touch_tap(fx: float, fy: float) -> None:
    """A tap on the picture at field pixel (fx, fy): a left click there."""
    _calls["touch"] += 1
    if _touch is not None:
        _touch.tap(fx, fy)


def touch_stick(dx: int, dy: int) -> None:
    """The on-screen stick: -1/0/+1 each way, (0, 0) when let go."""
    _calls["touch"] += 1
    if _touch is not None:
        _touch.stick(dx, dy)


def touch_fire() -> None:
    if _touch is not None:
        _touch.fire()


def touch_back() -> None:
    if _touch is not None:
        _touch.back()


def touch_key(name: str) -> None:
    """One key of the strip (`TouchInput.strip_keys`)."""
    if _touch is not None and _flow is not None:
        _touch.key(name, _flow)


def label(text: str) -> "tuple[int, int, bytes] | None":
    """A control's label in the game's charset: (w, h, 1 byte a pixel)."""
    return _labels.get(text)


def send(event_name: str) -> bool:
    """Test hook: push one `InputEvent` by name (``adb shell am broadcast``).

    Debug builds only (the receiver is registered in `MainActivity` when the
    app is debuggable). Goes through the same queue a touch will.
    """
    if _backend is None:
        return False
    try:
        event = InputEvent[event_name.upper()]
    except KeyError:
        return False
    _backend.push(event)
    return True


def profile(name: str) -> str:
    """Test hook: switch every option to a preset (``original``/``updated``)
    and commit it, as choosing the preset row on the options screen does."""
    if _flow is None or (_backend is not None and _backend.recorder is not None):
        return ""   # a recorded session keeps the preset it started on
    _flow.options.apply_profile(name)
    _flow._commit_options()
    return options_module.profile_of(_flow.options.values)


def option(key: str, value: str) -> str:
    """Test hook: set one row of the options screen and commit it, as leaving
    that screen with the row changed does."""
    if _flow is None or key not in _flow.options.values:
        return "unknown option"
    _flow.options.values[key] = value
    _flow._commit_options()
    return f"{key} = {_flow.options.values[key]}"


def screen() -> str:
    return _flow.screen.name if _flow is not None else ""


def toggle_stress() -> bool:
    """Two fingers. The proof's stress redraw is gone: the real renderer now
    draws every screen, so the play screen is the load to measure."""
    return False


def music_chunk(jiffies: int) -> "bytes | None":
    """The next ``jiffies`` of the title tune as 16-bit PCM, or None for silence.

    Scoped as the desktop scopes it (`AudioMixin._INTRO_MUSIC_SCREENS`): only
    on the title and selection screens, and from the first sample each time
    it starts again. After the first launch it is read from the loop cut
    cached on the phone, so nothing is emulated (see `IntroLoop`).
    """
    _calls["music"] += 1
    global _music_on
    assert _music is not None
    screen = _flow.screen if _flow is not None else None
    want = screen in PygameRenderer._INTRO_MUSIC_SCREENS
    if not want:
        _music_on = False
        return None
    if not _music_on:
        _music.restart()
        _music_on = True
    t0 = time.perf_counter()
    # First launch only: until the loop is cut and cached (~3.5 min of title
    # music) the emulator shares the interpreter lock with every frame, and
    # the title and selection draw at ~20-24 fps. Making it wait for each
    # frame instead was measured slower (18-19 fps), so it is left alone.
    data = _music.take(jiffies)
    spent = time.perf_counter() - t0
    if spent > 0 and _music.emulating:
        _music_ratio.append((jiffies / JIFFY_HZ) / spent)
    return data


def sfx_rate() -> int:
    """The effects mixer's rate: what the desktop opens its mixer at."""
    return sfx.EXPORT_SAMPLE_RATE


def note_underruns(count: int) -> None:
    """The AudioTrack's underrun count, for the HUD."""
    global _underruns
    _underruns = count


def music_rate() -> int:
    assert _music is not None
    return _music.sample_rate


def stats() -> str:
    """The read-out line, asked for by the host (the pull path)."""
    _calls["stats"] += 1
    return _stats_line()


def _stats_line() -> str:
    if _error:
        return _error
    if _backend is None:
        return "starting"
    ratio = sum(_music_ratio) / len(_music_ratio) if _music_ratio else 0.0
    music = (
        "music off" if not _music_on
        else f"music emulating x{ratio:.1f}" if _music is not None and _music.emulating
        else "music looped"
    )
    menu = _backend._renderer._menu
    panel = (f"  cur {menu.cursor} moves {_backend.cursor_moves}"
             f" crew {menu.selected_crew}"
             if menu is not None and _backend.screen_name == "PLAYING" else "")
    return (
        f"{_backend.screen_name}{panel}  loop {_backend.loop_fps():.1f} fps  "
        f"draw {_backend.draw_ms():.2f} ms"
        f" (cpu {_backend.draw_split()[0]:.2f} wait {_backend.draw_split()[1]:.2f})"
        f"  calls/s {_call_rates()}  {music}"
        f"  underruns {_underruns}"
        f"  saves {_backend.saves}  same {_backend.frames_skipped}"
        + (f"  stress {_backend.stress_fired}" if _backend.sfx_stress else "")
    )
