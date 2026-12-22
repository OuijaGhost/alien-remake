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
  two-ABI debug build was 63 MB). `app/proguard-rules.pro` keeps the methods
  Python calls by name. It is signed with your key when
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
4. **The CRT look starts off.** It costs about 9 ms of every frame on the
   phone, so a preset is not allowed to turn it on unasked: the first time
   the app saves its settings the CRT row is set to `off`. After that the
   options screen's CRT row is obeyed, and `subtle` and `full` look as they
   do on the desktop, border included (DEC-050).
5. The window is always full screen and always landscape.

## How it stays the desktop's game

| Piece | Where | What it does |
|---|---|---|
| Kotlin app | `android/` | Finds the disk, starts Python, shows frames, plays the tune, mixes and plays the effects (`SfxMixer.kt`), passes touches on |
| Bridge | `android/app/src/main/python/alien_android.py` | An `AppRenderer` for `run_app`: wraps the desktop renderer and hands out its window, which the phone sizes to its whole screen at C64 resolution, so the border, the turn indicator and the CRT look are the desktop's own presentation |
| pygame stand-in | `src/alien_remake/render/pglite.py`, `pglite_mixer.py` | The part of pygame the renderer and the sound code use, in numpy |
| Touch | `src/alien_remake/render/touch.py` | Turns touches into the clicks, keys and joystick positions a desktop player produces |
| Session | `src/alien_remake/session.py` | Builds games from the options exactly as the desktop's `main` does |
| Save | `src/alien_remake/resume.py` | Saves and restores a running game |
| Trace | `src/alien_remake/render/trace.py`, `tools/android/replay_trace.py` | Records a phone session pass by pass and replays it on the desktop |

Checks that hold it there (all in `tests/`, run by `pytest`):

- **Pixels:** `test_pglite_parity.py` draws every screen in both presets
  through real pygame and through the stand-in; all 85 frames and their
  borders are identical, and each drawing primitive is checked on its own.
  So are 14 frames of the whole phone-sized window with the CRT look off,
  `subtle` and `full`.
- **Input:** `test_touch_input.py`: a tap is the desktop's click, the stick
  repeats at the desktop's rate, the strip offers exactly the keys each
  screen's handler reads.
- **Whole games:** `test_trace_replay.py`: a session played by touches and
  the same inputs given to the desktop as real pygame events leave the same
  `GameState`, panel and screen after every pass. The same replay was run on
  sessions recorded on the phone.
- **Sound:** `test_pglite_mixer.py`: every effect loads to the bytes pygame
  holds, and voices are mixed as SDL mixes them. On the phone the mixing is
  done in Kotlin, told only which clip starts or stops on which channel (the
  audio thread never waits for Python); a debug build checks at launch that
  it gives the same bytes as the numpy mixer. `test_audio_intro.py`: the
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
`--es option crt=subtle` (any options row), `--ez digest true`,
`--ez sfxstress true` and `--ez crtbench true`, and show
a frame-rate read-out.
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
| Play with sound effects, UPDATED, 56 s | 30 fps shown, draw 16.2 ms median, 0 underruns on either audio track | 2026-12-21 |
| Audio stress: an effect started every second for 90 s of play | 103 effects, 30 fps shown (min 29), draw 15.5 ms median, 0 underruns on either track; the same over 30 s of the selection screen with the tune | 2026-12-21 |
| Kotlin effects mixer against the numpy one, on the phone | same bytes (checked at every launch of a debug build) | 2026-12-21 |
| `am kill` in the background, then relaunch | a new process restored the game at the same tick (141) with the same state digest | 2026-12-21 |
| 20 s in the background | 24 game ticks between two pauses 23.5 s apart, 3.5 s of them in front (185 if the background had counted) | 2026-12-21 |
| System back key | backed out of a crew's menu; three more presses left the game in front and running | 2026-12-21 |
| Play with the CRT look off / `subtle` / `full` | draw 15.2 / 24.2 / 24.6 ms median; 30 fps shown in all three, lowest half-second sample 30 / 27 / 29 | 2026-12-21 |
| Release APK | 34,972,179 bytes (the two-ABI debug build was 63,206,251), no disk-derived file inside; runs on the phone at 30 fps with effects | 2026-12-21 |

### Before and after the efficiency work (Pixel 7, Android 17, 2026-12-21)

Each run starts from cleared data and is driven by touch through the same
states. "Before" is commit 07642d0; "after" is the frame hand-off in which
the game loop pushes each new frame to Kotlin and an unchanged frame is not
sent. CPU is the whole process as a share of one core.

| State | Before | After |
|---|---|---|
| First-run screen (still) | 127% | 60% |
| First launch, tune being emulated | 151%, 21.6 fps, 359 music underruns | 79%, 29.2 fps, 0-1 underruns |
| First launch, time until the tune's loop is cut | 253 s | 206 s |
| Selection screen (still) | 111% | 43% |
| Play, CRT off | 121% | 52% |
| Play, CRT `subtle` / `full` | 136% / 135% | 101% / 101% |
| Kotlin's work per frame | 6-7 ms | 0.3-0.6 ms |
| CRT chain alone, repeated picture | 6.7 ms | 1.2 ms |
| Disk decode and effects, first launch | 8.3 s | 8.5 s |

The frame rate in play was 29.4 fps before and after. The same build with
the old pull path (`--ez pull true`) used 101% in play and 94% on the
selection screen, and during the first launch its draw waited 24 ms of 35
for the interpreter lock. After the change the game loop is 39-43% of a core
on a still screen, the music thread 8-9%, effects 2-5%, drawing 2%.

This phone lowers its clock when the load is light (0.45 GHz on average in
play), so CPU share understates a saving made after that point. Counted as
instructions executed a second (`simpleperf stat --app`), caching whole
rendered lines of text and the CONTROL list's fixed rows took play from
210 million to 106 million, the selection screen from 98 to 83 million, and
play with the CRT `full` from 1,033 to 941 million.

Not checked on the phone:

- the power key (screen off and on). It takes the same path as going home
  and coming back, which is checked, but pressing it locks this phone;
- turning the phone over. The app is fixed to landscape and keeps running
  through the change rather than restarting;
- a clean install from nothing (the first-launch disk picker), and a release
  signed with a release key.

## DEC-049 — the game pauses and saves when the app leaves the foreground (owner, 2026-12-21)

The one behaviour on the phone that is neither input nor on the desktop:
leaving the app stops the game on the pass it is on, with no game time
passing, and saves it; a killed app restores the same game on launch
(`alien_remake.resume`). The owner was asked and chose to keep it.

## DEC-050 — the CRT look is an option on the phone, off to start (owner, 2026-12-21)

Shown the phone's measurements, the owner chose to have the CRT look built as
an option rather than left out. It is drawn by the desktop's own presentation
code and starts off: the first settings an install saves get `crt = off`
(a marker file, `data/crt-default-applied`, records that this was done), and
from then on the options screen's CRT row decides. With UPDATED chosen and
the CRT off the options screen reads CUSTOM, because UPDATED's own CRT value
is `subtle`.

## DEC-051 — the CRT's trail is a length of time (owner, 2026-12-21)

The phosphor trail used to be applied once per present, so it lasted four
times longer on a phone presenting 30 times a second than the 120 Hz tube it
was designed on. It is now measured in time (DISC-374): the phone's CRT look
has the desktop's trail. This applies to the desktop as well, which also
stops making presents its display cannot show.
