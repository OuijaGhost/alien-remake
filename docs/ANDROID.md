# Alien on Android

The phone runs **the desktop game itself**: the same Python core, the same
`run_app` loop, the same `GameFlow`, and the desktop's own renderer. Only the
window, the speakers and the input devices are the phone's. Measured on a
Pixel 10 Pro XL (arm64); figures and dates are in the last section.

Nothing from the disk is in the app. On first launch it asks for your own
`.nib` image and decodes it on the phone, as the desktop does.

## Build and install

```
cd android
set JAVA_HOME=C:\Android\jdk17
gradlew assembleDebug
adb install -r app\build\outputs\apk\debug\app-debug.apk
```

- `android/local.properties` (not committed) needs `sdk.dir`. Chaquopy finds
  Python 3.12 through the `py` launcher.
- One ABI is built by default (`arm64-v8a`). For the x86_64 emulator add
  `-Pabis=arm64-v8a,x86_64`.
- **Release:** `gradlew assembleRelease` gives a minified build (35.0 MB; the
  two-ABI debug build was 63 MB). It is signed with your key when
  `android/keystore.properties` exists (git-ignored; `storeFile`,
  `storePassword`, `keyAlias`, `keyPassword`), otherwise with this machine's
  debug key, which installs for testing but is not a release signature.
- **First launch:** the app asks for your `.nib`, or uses one already copied
  to `Android/data/com.alienremake.poc/files/`. It then decodes the disk
  (under a second), renders the sound effects once, and asks which edition
  you want, as the desktop's first run does.

## Controls

The picture is drawn at the largest whole-number scale that leaves room at
both sides; the controls sit in those margins, never over the picture. Every
control sends an input the desktop already accepts
(`docs/ANDROID_INPUT.md`, DEC-048):

| Control | Where | It is the desktop's |
|---|---|---|
| Stick, 8 ways | left | joystick: one step on the push, then 7.83 steps a second while held |
| `fire` | right | Space / joystick button |
| `back` | right, top | Escape: backs out of a crew's menu in play; returns to the menu elsewhere. It never closes the game |
| Key strip | right, bottom | the keys the current screen reads and nothing else: `1` `Q` on the first menu, `Y` `N` at the two questions, `1`-`5` on game selection (`1`-`4` under ORIGINAL), `K` (skip turn) when turns are on |
| Tap on the picture | UPDATED only | a left mouse click there: panel rows, room markers, menu rows. A near miss goes to the nearest target within a fingertip (48 dp) |

- **ORIGINAL has no pointer**, on the phone as on the desktop: taps on the
  picture do nothing and the stick and `fire` carry the game.
- On game selection under the classic front end the desktop wants Ctrl+1 /
  Ctrl+2. The strip's `1` and `2` go through the joystick's two select
  buttons instead, which the desktop accepts without the chord.
- The system back gesture is the on-screen `back`.
- The developer keys (F1-F5) are not on the phone.

## What differs from the desktop

Only what the phone forces:

1. **Input**, as above.
2. **Leaving the app stops the game.** When the app leaves the foreground
   (home, the screen turning off, another app) the game stops on the pass it
   is on and is saved; back in front, it carries on, and no game time has
   passed. If Android kills the app meanwhile, the next launch restores the
   same game: the whole simulation (its random generator, queued orders and
   timers included), the turn order, and your place in the CONTROL panel.
   The desktop has no equivalent because nothing closes it behind your back.
   Kept by the owner's decision (DEC-049, 2026-12-21).
3. **The title tune is cut once, then looped.** On the very first launch the
   tune is emulated live until its loop can be cut (about 3.5 minutes of
   title music); the cut is the one the desktop's `intro.wav` /
   `intro_loop.wav` use, byte for byte, and is cached. Until it is cached the
   title and selection screens run at about 18-26 fps.
4. **The CRT look is not drawn yet** (see below).
5. The window is always full screen and always landscape.

## How it stays the desktop's game

| Piece | Where | What it does |
|---|---|---|
| Kotlin app | `android/` | Finds the disk, starts Python, shows frames, plays two audio tracks, passes touches on |
| Bridge | `android/app/src/main/python/alien_android.py` | An `AppRenderer` for `run_app`: wraps the desktop renderer, hands out its 320x200 field |
| pygame stand-in | `src/alien_remake/render/pglite.py`, `pglite_mixer.py` | The part of pygame the renderer and the sound code use, in numpy |
| Touch | `src/alien_remake/render/touch.py` | Turns touches into the clicks, keys and joystick positions a desktop player produces |
| Session | `src/alien_remake/session.py` | Builds games from the options exactly as the desktop's `main` does |
| Save | `src/alien_remake/resume.py` | Saves and restores a running game |
| Trace | `src/alien_remake/render/trace.py`, `tools/android/replay_trace.py` | Records a phone session pass by pass and replays it on the desktop |

Checks that hold it there (all in `tests/`, run by `pytest`):

- **Pixels:** `test_pglite_parity.py` draws every screen in both presets
  through real pygame and through the stand-in; all 85 frames and their
  borders are identical, and each drawing primitive is checked on its own.
- **Input:** `test_touch_input.py`: a tap is the desktop's click, the stick
  repeats at the desktop's rate, the strip offers exactly the keys each
  screen's handler reads.
- **Whole games:** `test_trace_replay.py`: a session played by touches and
  the same inputs given to the desktop as real pygame events leave the same
  `GameState`, panel and screen after every pass. The same replay was run on
  sessions recorded on the phone.
- **Sound:** `test_pglite_mixer.py`: every effect loads to the bytes pygame
  holds, and voices are mixed as SDL mixes them. `test_audio_intro.py`: the
  phone's looped tune is the desktop's files.
- **Save:** `test_resume.py`: a restored game is equal to the saved one and
  stays equal through 500 further steps of play.

### Recording a session on the phone (debug builds)

```
adb shell am start -n com.alienremake.poc/.MainActivity --ei trace 1984 --es profile original
(play)
adb exec-out run-as com.alienremake.poc cat files/out/trace.jsonl > trace.jsonl
python tools/android/replay_trace.py trace.jsonl
```

The trace holds inputs, clock values and state digests only. Debug builds
also accept `adb shell am broadcast -a com.alienremake.poc.INPUT` with
`--es event FIRE` (any `InputEvent`), `--es profile updated`,
`--ez digest true` and `--ez crtbench true`, and show a frame-rate read-out.
Release builds have none of these.

## Measurements (Pixel 10 Pro XL)

| | Result | When |
|---|---|---|
| Disk decode on first launch | 0.85 s | 2026-12-20 |
| Live play, ORIGINAL, 150 s | 30 fps shown (min 30), draw 15.4 ms median, 0 audio underruns | 2026-12-20 |
| Live play, UPDATED, 150 s | 30 fps shown (min 29), draw 15.4 ms median, 0 audio underruns | 2026-12-20 |
| Title and selection, music looped | 29.4-29.7 fps loop, 30 shown | 2026-12-20 |
| Held stick, 6.0 s | 47 cursor steps in each preset (7.83 Hz gives 47-48) | 2026-12-21 |
| Touch-driven session replayed on desktop | ORIGINAL 3876 passes, UPDATED 3611: same state, panel and screen after every pass | 2026-12-21 |
| Release APK | 34,955,795 bytes, no disk-derived file inside | 2026-12-21 |

Not yet measured on the phone (built and tested on the desktop):

- sound effects in play, and the 90-second audio stress run;
- kill-and-relaunch restore, screen off/on, rotation;
- the CRT chain's cost. On the development PC it is about 8 ms a frame at the
  phone's size, and drawing is roughly four times slower on the phone, so it
  is expected to exceed the 33 ms frame budget; until it is measured there
  the phone does not draw the CRT look, whatever the options screen says;
- the release build running on the phone, and a clean install.

## DEC-049 — the game pauses and saves when the app leaves the foreground (owner, 2026-12-21)

The one behaviour on the phone that is neither input nor on the desktop:
leaving the app stops the game on the pass it is on, with no game time
passing, and saves it; a killed app restores the same game on launch
(`alien_remake.resume`). The owner was asked and chose to keep it.
