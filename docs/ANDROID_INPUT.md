# Android input map (box P1) — signed off (DEC-048)

The phone feeds **only inputs the desktop already accepts**, through the
desktop's own entry points. Nothing here adds a rule; where a choice has no
ROM or desktop basis it is marked **[owner]**; the owner signed off all
three as proposed on 2026-12-20 (DEC-048, at the end).
Desktop facts below were read from `render/pygame_app.py` (`pa`),
`core/flow.py` and `core/menu.py`; line numbers as of commit 98a9b5e.

## Two entry points already exist on the desktop

| Desktop path | What it does | Phone source |
|---|---|---|
| **Pointer** — `PygameRenderer._pointer_down(pos, screen)` (pa:1853) | Hit-tests the 320x200 field: panel rows, room markers (3 px slop), front-end rows and buttons. On PLAYING one click = place cursor + fire. Its docstring already names touch (FINGERDOWN) as a caller. | **A tap on the picture**, converted to field pixels. |
| **Joystick** — directions + fire, repeat 7.83 Hz with no initial delay (pa:1592-1609, `JOY_REPEAT_HZ`) | Off PLAYING: UP/DOWN/LEFT/RIGHT/FIRE events. On PLAYING: `_handle_play_key(K_UP/K_DOWN/K_LEFT/K_SPACE)`. Buttons 0/1 = SELECT_FULL/SHORT on selection. | **An on-screen stick and FIRE button.** |

Under **ORIGINAL the pointer is off** (`options.pointer_allowed`, DEC-044),
so taps on the picture do nothing there, exactly as mouse clicks do nothing
on the desktop; the stick and keys carry everything.

## Proposed phone layout

Landscape. The field is drawn at the largest integer scale (as now); the
space left and right of it holds the controls, never over the picture.

- **Left margin: stick** (8 ways; the game reads up/down/left/right — a
  diagonal sends both, as a joystick does). Held = the desktop's repeat.
- **Right margin: FIRE** (large) and **BACK** (Escape: backs out of the panel
  on PLAYING, ABANDON elsewhere — pa:1544-1558).
- **Right margin, below: a key strip** showing only the keys the current
  screen reads (table below), e.g. `1 ALIEN  Q QUIT` on WELCOME, `Y  N` on
  the instructions prompt. **[owner]** the strip's look: C64-font labels on
  the border colour (signed off, DEC-048).
- **Picture: tap = pointer** (UPDATED only).

## Per screen: what the phone must be able to send

| Screen | Events read (flow) | Phone |
|---|---|---|
| FIRST_RUN | UP/DOWN/LEFT/RIGHT, SELECT_FULL/SHORT, FIRE, ABANDON | stick, FIRE, tap a row |
| BOOT | any | FIRE / tap |
| LOADING_MENU, LOADING_PLAY, TITLE | FIRE / ABANDON skip (refused under ORIGINAL) | FIRE, BACK |
| NOTICE | FIRE, 1, Y, N | FIRE |
| WELCOME | 1 → instructions, Q → exit advert | strip `1` `Q` |
| INSTRUCTIONS | Y, N, FIRE | strip `Y` `N`, FIRE |
| INSTRUCTION_PAGES | Y/N/FIRE/1/2 next | FIRE |
| GAME_SELECTION | 1–5 (CREDITS off under ORIGINAL); UPDATED: UP/DOWN + FIRE | strip `1`…`5`; stick+FIRE (UPDATED); tap a row (UPDATED) |
| OPENING, EXIT_ADVERT | timed | — |
| INTRO_PROMPT | Y, N | strip `Y` `N` |
| INTRO_LEGEND | FIRE/1/Y/N | FIRE |
| MANUAL, CREDITS | next/previous/leave | stick LEFT/RIGHT, FIRE, BACK, tap buttons |
| OPTIONS | UP/DOWN row, LEFT/RIGHT change, FIRE leave | stick, FIRE, tap |
| ENDED | FIRE/1/Y/N | FIRE |
| PLAYING | panel: up/down/fire/back; rooms by pointer | stick up/down, FIRE, BACK; tap rows and room markers (UPDATED); `K` skip turn when turns are on |

**Ctrl+1 / Ctrl+2 on the selection screen** (the CLASSIC front end's chord,
pa:1573-1579): the phone sends what the joystick sends — buttons 0/1 →
SELECT_FULL/SHORT — so the strip's `1`/`2` there go through the joystick
path, which the desktop already accepts without the chord. **[owner]**
signed off (DEC-048).

**Not mapped** (desktop-only or developer): F11/Alt+Enter fullscreen (the
phone is always full screen), F1–F5 developer keys (only with DEVELOPER on;
not on the phone — signed off, DEC-048), window close (Android's own back/home is box L3).

## Implementation notes (for P2–P4, after sign-off)

- Taps: `_pointer_down` takes *window* coordinates. The phone maps a touch
  to field pixels (its own integer scale and offset), then to the renderer's
  window through `field_rect()` (the pglite window is 320x200 at scale 1, so
  field = window offset by the border).
- Stick/FIRE/BACK/keys reach the renderer on the game-loop thread, through a
  queue drained in `AndroidBackend.poll_input`: off PLAYING they become
  `InputEvent`s (as `_MENU_KEYS` makes them); on PLAYING they call
  `_handle_play_key` with the same `K_*` the joystick uses.
- Repeat: the renderer's own joystick repeat logic is reused, not re-timed in
  Kotlin, so ORIGINAL keeps the measured 7.83 Hz (T5, DISC-358).

## DEC-048 — the phone's input choices (owner, 2026-12-20)

The three points above with no ROM or desktop basis were decided by the
owner, as proposed:

1. The key strip shows C64-font labels on the border colour, and only the
   keys the current screen reads.
2. On GAME_SELECTION the strip's `1`/`2` go through the joystick path
   (buttons 0/1 → SELECT_FULL/SHORT), which the desktop accepts without the
   CLASSIC front end's Ctrl chord.
3. The developer keys F1–F5 are not on the phone.

Everything else on this page feeds only events the desktop already accepts.
