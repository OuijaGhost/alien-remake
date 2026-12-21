# Android proof of concept (2026-12-20)

**Question:** can the remake's Python core run on an Android phone at 30 fps,
with touch input and the title music played live?

**Answer: yes.** Measured on a Pixel 10 Pro XL (Android, arm64), debug build.

## What was built

| Piece | Where | What it is |
|---|---|---|
| Kotlin app | `android/` | One activity: finds the disk image, starts Python, shows frames, plays audio. |
| Python bridge | `android/app/src/main/python/alien_android.py` | An `AppRenderer` backend for the phone. Runs the project's own `run_app` loop and `GameFlow` unchanged on a Python thread. |
| Indexed renderer | `src/alien_remake/render/indexed.py` | pygame-free 320x200 frame of C64 colour indices (numpy). Draws the title only. |
| Title ROM tables | `src/alien_remake/screens/title.py` | Moved out of `render/frontend.py` so both backends read one source (the DISC-240 split pattern). |
| Live music | `IntroStream` in `src/alien_remake/audio/intro.py` | The intro emulation one jiffy at a time; `render_intro` is now this loop run `n` times. |

The app packages `src/` as-is through Chaquopy 17.2 (Python 3.12, numpy
1.26.2). `alien_remake.core` and `alientools` run unmodified.

## Fidelity checks

- `tests/test_indexed_render.py`: the Android title equals the desktop pygame
  title **pixel for pixel** at 0, 1, 3 and 5 letters revealed.
- `IntroStream` output is byte-identical to the previous `render_intro`
  (SHA-256 of 20 s of PCM, SID write log and frame ends unchanged), and
  streamed chunks concatenate to the batch render.
- The disk is decoded **on the phone** from the player's `.nib` with
  `alientools extract`. Nothing from the disk is bundled in the APK.

## Measurements (phone)

| | Title screen | Stress: full 1000-cell redraw every frame |
|---|---|---|
| Frames shown per second | 30 (median), 29-31 | 30 (median), 29-31 |
| Game loop (`run_app`, 30 Hz target) | 29.2 fps | 29.2 fps |
| Python draw + hand-off per frame | 0.7 ms median (title only) | 6.8 ms median, 11.5 ms worst |
| Kotlin index-to-ARGB conversion | ~4.7 ms | ~4.7 ms |
| Music emulation speed | 2.2x real time median, 1.4x worst | 2.1x median, 1.3x worst |
| Audio underruns over 90 s | 0 | 0 |

- First-run disk decode on the phone: 0.85 s. Later launches: instant.
- The game loop runs 29.2 fps on desktop too (29.7); that is `run_app`'s own
  pacing, not the phone.
- Stress mode is a measuring aid: it is roughly what a full play-screen
  redraw costs, and it fits in a third of the 33 ms frame budget.

## What the measurements taught

- **The GIL is the constraint, not the CPU.** With CPython's default 5 ms
  switch interval the music thread made the loop wait for most of a frame
  (28 fps, 4-6 ms draw). `sys.setswitchinterval(0.0005)` restored 30 fps
  shown at the cost of some music headroom (about 3.5x down to 2.2x).
- **Music headroom is the thinnest margin.** At worst it ran 1.3x real time.
  It never underran (the AudioTrack holds 0.5 s), but a busier play screen
  plus sound effects could squeeze it. If that happens, the fallback is to
  port `mos6502.py` + `sid.py` to Kotlin and check the PCM against
  `IntroStream` byte for byte.

## Touch in the proof

- One finger: `InputEvent.ABANDON`, the title's existing skip (Escape on the
  desktop). The first tap reveals all letters; the second goes to game
  selection.
- On any screen other than the title, a tap goes back to the title. That is
  **test scaffolding**, not game behaviour.
- Two fingers: toggle stress mode (`adb shell am start --ez stress true ...`
  does the same, because adb cannot two-finger tap).

## Not done (the real port)

- Every screen except the title. The renderer mixins in `render/` are pygame
  throughout and need an indexed equivalent, screen by screen, each checked
  against the desktop like the title is.
- Touch controls for play: panel rows are 1/25 of the screen height (too small
  for fingers), and ORIGINAL turns the pointer off, so it needs an on-screen
  joystick or keypad that feeds the same inputs.
- Sound effects, the CRT layer, save/resume when Android suspends the app, the
  settings file location, and the `out/` writes.
- A release build: the debug APK is 62 MB (Python, numpy, both ABIs).

## Build and run

```
cd android
set JAVA_HOME=C:\Android\jdk17
gradlew assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

`local.properties` (not committed) needs `sdk.dir`. Chaquopy finds Python 3.12
through the `py` launcher. On first launch the app asks for your `.nib`, or
uses one already copied to `Android/data/com.alienremake.poc/files/`.
