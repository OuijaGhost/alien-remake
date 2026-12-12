"""Drive the original ALIEN in the oracle through its own CONTROL panel.

`alien_oracle.py` runs the original with no input. This module adds the
player: a joystick in control port 2, fed to the game one *read* at a time,
with every action checked against the game's own cells afterwards.

    python tools/oracle/alien_input.py          # self-test: a MOVE order, proven

    from alien_input import Driver
    d = Driver(k=0)                 # walking.vsf, DALLAS's order menu open
    d.move("ripley", "corridor_1")  # -> dict of the cells that prove it
    d.wait_until(lambda: d.loc(3) == 8)
    d.on_pass(lambda m: ...)        # a per-pass recorder; d.trace(n) = n rows

The driver watches `$719D` and `$71F2`. The machine keeps one handler per
PC, so a later `m.add_watch` on either would replace it: the driver chains
to a handler already there and re-installs itself in front of a newer one
at each `tap`/`idle` (so `alien_oracle.run_passes(d.m, ...)` works between
taps), but `on_pass` is the supported way to record while driving.

How input reaches the game (all [C], from docs/re/ALIEN.annotated.asm)
----------------------------------------------------------------------
* `read_input $71B0` is the only reader. It looks at the KERNAL key cell
  `$C5` first (`$40` = no key) and then does `LDA $DC00` at **`$71F2`**:
  `$7F` nothing, `< $70` fire (code 4), bits 0-1 `= 2` up (code 1), `= 1`
  down (code 2); anything else (left/right) with a crew member selected
  jumps the cursor to the QUIT row (`$7B8B`). The code lands in `$71AF`.
* `sub_7453` calls it **once per main-loop pass** (`$719D`, ~7.9/s) and acts
  on it at once: there is no debounce and no auto-repeat counter, so a stick
  held for n passes is n steps. After a fire `wait_keypress_flash $8660`
  spins (at least 256 reads) until the stick is released.
* So the driver does not hold the stick for a number of frames. It watches
  `$71F2` and sets the port byte for exactly one read, then neutral: one tap
  is one step, whatever the frame timing. `tap()` returns at the next loop
  head, when the step has been fully acted on.

The panel (screen columns 30-39; the cursor row is `$64E5`)
-----------------------------------------------------------
* `$64FB = 0`, the CONTROL list (`$746A`): rows 2-8 the seven crew (row =
  slot + 1), row 10 "indicate location", rows 13/14/15 the three decks.
* `$64FB = 1..7`, that crew member's order menu (`$7AEB`): row 2 the duct
  entry/exit (only when drawn), rows 3-7 "move to" (room ids in `$7914,row`),
  row 10 USE, row 11 GET ITEM, row 12 LEAVE ITEM, row 14 ATTACK or
  REMVGRILLE, row 15 the Jones/net line, rows 16-17 the room's special
  option, row 18 QUIT. Blank rows (screen code `$A0`) are skipped.
* `$64FB = 1..7` with `$64FC = 1`, the GET ITEM list (`$8579`): rows 2.. the
  items in the room (ids in `$82BF,row-2`), row 18 back.
* `$64FB = $10` / `8`, the two INDICATE LOCATION pages (`$75E7`): rows 1-17
  are rooms 0-16 / 17-33; row 0 / row 18 leave or flip the page.

The snapshot `walking.vsf` starts with **DALLAS selected** (`$64FB = 1`) and
already walking to CORRIDOR 1 (`$64E6[1] = 8`); every function below first
navigates from whatever state the panel is in.

Functions and the cells that prove each (see `Driver`)
------------------------------------------------------
* `select(crew)`            `$64FB` = slot (it is 0 again if the game bounced
                            a dead/asleep/collapsed member, `$7720`).
* `move(crew, room)`        `$64E6[slot]` = room id, `$64EE[slot]` > 0,
                            `$650C[slot]` = 0; later `$7935[slot]` = room.
* `duct(crew)`              `$64E6[slot]` = room + `$80` (entering) or the
                            room (leaving); on arrival `$6501[slot]` flips.
* `get(crew, item)`         `$82E3[item]` = slot + `$A0` (first hand) or
                            slot + `$80` (second), `$829A`/`$829B` = item id.
* `leave(crew)`             `$82E3[item]` = the room (+ `$40` in a duct) and
                            the hand cell back to `$FF` (`drop_item $84FB`).
* `use(crew)`               row 10: with two items held the hands swap
                            (`$829A`/`$829B` and the `$82E3` values exchange,
                            `$848E`). Row 9, the item in the first hand, does
                            nothing when fired (`$8417`), and with one item
                            row 10 is blank: USE only chooses which of two
                            items is the one in use.
* `remove_grille(crew)`     `$650C[slot]` = 1 and `$64EE[slot]` > 0; when the
                            countdown ends `$8676[room]` = 0 (`$8757`).
* `attack(crew)`            `$650C[slot]` = 2 (`$48F4`) or 3 (`$541F`);
                            offered only while row 14 reads ATTACK, i.e. the
                            Alien (or the android) is with them.
* `special(crew, row=16)`   `$64D0` names the room's option: 1 scuttle
                            (`$64CF` = 1, `$657B` = 9, `$58E3`), 2 airlocks
                            (row 16 flips `$5751`, row 17 `$5752`, `$5918`),
                            3 hypersleep (`$64D1[slot]` = 1, `$7935[slot]`
                            = `$95`, `$5942`), 5 launch (`$5B95`: Mother's
                            refusal is drawn and wiped inside the fire, so
                            the driver records it at `$5BB3`; the accepted
                            path is counted at `$5BF4`).
* `walk(crew, [rooms])`     `move` hop by hop, waiting on `$7935[slot]`.
* `deck(n)`                 `$402A` = 0/1/2 (`$7132/$7112/$7122`).
* `indicate(room)`          `$64F7` = room, `$64BE` = 1, `$402A` = its deck.
* `choose(crew, text)`      any other row, by its label.

Not driven, and why
-------------------
* Keyboard: `read_input` also takes `$C5` codes (`$3C` fire, 6 up, 3 down,
  4 = to QUIT) and `pause_check $6483`; the joystick covers all of them, so
  no key is pressed.
* Anything before play (title, game selection, the opening): the only
  snapshot is already in play.
* ATTACK is on the panel only while the Alien (or the exposed android) is
  in the room, and the special options only in their rooms, so from the
  snapshot they take a `walk` or a `wait_until` first; each function raises
  `InputError`, quoting the panel, when its row is not there.
* A launch that Mother accepts (`$5BF4`) and the endings were not reached:
  from this snapshot she refuses (crew still aboard). INDICATE has no row
  for NARCISSUS (room 34). "Catch Jones" (row 15, `$8784`) is reachable
  with `choose` but was never on the panel in the runs made.
* Measured from walking.vsf with this file (Archive/oracle-probes/
  input-driver/): MOVE, duct in, GET x2, USE, LEAVE, REMVGRILLE, ATTACK,
  scuttle, both airlocks, hypersleep, a refused launch, the three decks and
  INDICATE on both pages all showed the cells listed above.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))
import alien_oracle as ao  # noqa: E402

MAIN_LOOP = 0x719D        # [C $719D]
JOY_READ = 0x71F2         # [C $71F2] LDA $DC00, the only joystick read
NEUTRAL, UP, DOWN, LEFT, RIGHT, FIRE = 0x7F, 0x7E, 0x7D, 0x7B, 0x77, 0x6F

CURSOR = 0x64E5           # panel cursor row
SELECTED = 0x64FB         # 0 CONTROL, 1-7 crew, 8/$10 indicate pages
GETLIST = 0x64FC          # 1 = the GET ITEM list is up
LOC, TGT, TMR, DUCT = 0x7935, 0x64E6, 0x64EE, 0x6501
PENDING = 0x650C          # 1 remove grille, 2 attack, 3 attack (android)
MOVE_ROOMS = 0x7914       # + row (3-7) = the room id that row moves to
ROOM_ITEMS = 0x82BF       # + (row - 2) = the item id on a GET ITEM row
ITEM_AT = 0x82E3          # + item id = room, or slot + $A0 / $80 when held
HAND1, HAND2 = 0x829A, 0x829B
GRILLE = 0x8676
DECK = 0x402A
NAMES = 0xA65E            # + slot * 10 = the crew name as drawn ($77D7)
ROW_QUIT = 18


class InputError(RuntimeError):
    """The panel did not get where it was sent (the message says what it read)."""


def _text(codes: bytes) -> str:
    out = []
    for c in codes:
        c &= 0x7F
        if 1 <= c <= 26:
            out.append(chr(64 + c))
        elif 0x30 <= c <= 0x39 or 0x41 <= c <= 0x5A:
            out.append(chr(c))
        else:
            out.append(" ")
    return "".join(out)


def _norm(s: str) -> str:
    return "".join(ch for ch in s.upper() if ch.isalnum())


class Driver:
    """The original with a hand on the joystick. `m` is an `alien_oracle`
    machine (made from the snapshot when omitted; `k` varies the RNG)."""

    def __init__(self, m: Any = None, k: int = 0) -> None:
        self.m = m if m is not None else ao.machine(k)
        self._queue: list[int] = []
        self.passes = 0
        self.reads = 0
        self._taken_at = -1
        #: Mother's answers to LAUNCH NARCISSUS, which are drawn and wiped
        #: inside the one fire: text at `$5BB3` (refused), a count at `$5BF4`.
        self.launch_refused: list[str] = []
        self.launch_accepted = 0
        self._listeners: list[Callable[[Any], None]] = []
        self._hooks: dict[int, tuple[Callable[[Any], None], Callable[[Any], None]]] = {}
        self._hook(JOY_READ, self._on_read)
        self._hook(0x5BB3, lambda m: self.launch_refused.append(self.message()))
        self._hook(0x5BF4, self._on_launch)
        self._hook(MAIN_LOOP, self._on_pass)
        from alien_remake.core import gamedata_snapshot as gd
        self.room_slugs: tuple[str, ...] = gd.ROOM_SLUGS

    # ------------------------------------------------------------ the hooks
    def _hook(self, pc: int, fn: Callable[[Any], None]) -> None:
        """Watch `pc` without taking it from anyone: the machine keeps one
        handler per PC (`Machine.traps`), so a handler already there is
        called after ours instead of being replaced."""
        prev = self.m.traps.get(pc)

        def handler(m: Any) -> None:
            fn(m)
            if prev is not None:
                prev(m)                 # it moves the PC on (a watch steps)
            else:
                m.cpu.step()

        self._hooks[pc] = (fn, handler)
        self.m.add_trap(pc, handler)

    def _rehook(self) -> None:
        """Put our hooks back in front of any watch added on the same PC
        since (`alien_oracle.run_passes` watches `$719D`, for one)."""
        for pc, (fn, handler) in list(self._hooks.items()):
            if self.m.traps.get(pc) is not handler:
                self._hook(pc, fn)

    def on_pass(self, fn: Callable[[Any], None]) -> None:
        """Call `fn(machine)` at every main-loop head from now on (use this,
        not `m.add_watch($719D)`, to record cells while driving)."""
        self._listeners.append(fn)

    def trace(self, passes: int) -> list[dict[str, list[int]]]:
        """Idle for `passes` passes and return `alien_oracle.read_cells` at
        each loop head, the same rows `trace_original` records."""
        rows: list[dict[str, list[int]]] = []
        fn = lambda m: rows.append(ao.read_cells(m))  # noqa: E731
        self._listeners.append(fn)
        try:
            self.idle(passes)
        finally:
            self._listeners.remove(fn)
        return rows

    # ------------------------------------------------------------ the stick
    def _on_read(self, m: Any) -> None:
        self.reads += 1
        if self._queue:
            m.set_joystick(2, self._queue.pop(0))
            self._taken_at = self.passes
        else:
            m.set_joystick(2, NEUTRAL)

    def _on_pass(self, m: Any) -> None:
        self.passes += 1
        for fn in self._listeners:
            fn(m)

    def _on_launch(self, m: Any) -> None:
        self.launch_accepted += 1

    def tap(self, byte: int) -> None:
        """One joystick byte for exactly one `$71F2` read, then run to the
        next main-loop head (the step, and any fire wait, is then done)."""
        self._rehook()
        self._queue.append(byte)
        for _ in range(3000):
            if not self._queue and self.passes > self._taken_at:
                return
            self.m.frame()
        raise InputError("the game stopped reading the joystick (ended?)")

    def idle(self, passes: int) -> None:
        """Run `passes` main-loop passes with the stick released."""
        self._rehook()
        end = self.passes + passes
        for _ in range(passes * 300):
            if self.passes >= end:
                return
            self.m.frame()
        raise InputError("the main loop stopped")

    def wait_until(self, pred: Callable[[], bool], max_passes: int = 600) -> int:
        """Idle until `pred()`; returns the passes waited, or -1 on timeout."""
        start = self.passes
        while self.passes - start < max_passes:
            if pred():
                return self.passes - start
            self.idle(1)
        return self.passes - start if pred() else -1

    # ------------------------------------------------------------- reading
    def peek(self, addr: int, n: int = 1) -> list[int]:
        return list(self.m.peek(addr, n))

    def cursor(self) -> int:
        return self.peek(CURSOR)[0]

    def selected(self) -> int:
        return self.peek(SELECTED)[0]

    def rows(self) -> list[str]:
        """The 19 panel rows as text (screen columns 30-39)."""
        return [_text(self.m.peek(0x0400 + r * 40 + 30, 10)) for r in range(19)]

    def loc(self, slot: int) -> int:
        return self.peek(LOC + slot)[0]

    def crew_names(self) -> list[str]:
        """Slots 1-7, from the game's own name table."""
        return [_text(self.m.peek(NAMES + s * 10, 10)).strip() for s in range(1, 8)]

    def slot(self, crew: int | str) -> int:
        if isinstance(crew, int):
            if 1 <= crew <= 7:
                return crew
            raise InputError(f"no crew slot {crew}")
        names = [_norm(n) for n in self.crew_names()]
        if _norm(crew) in names:
            return names.index(_norm(crew)) + 1
        raise InputError(f"no crew member {crew!r} in {names}")

    def room(self, room: int | str) -> int:
        if isinstance(room, int):
            return room
        want = _norm(room)
        for i, s in enumerate(self.room_slugs):
            if _norm(s) == want:
                return i
        raise InputError(f"no room {room!r}")

    def state(self, slot: int) -> dict[str, int]:
        """The cells an order shows up in, for one slot."""
        return {
            "selected": self.selected(), "cursor": self.cursor(),
            "loc": self.peek(LOC + slot)[0], "tgt": self.peek(TGT + slot)[0],
            "tmr": self.peek(TMR + slot)[0], "duct": self.peek(DUCT + slot)[0],
            "pending": self.peek(PENDING + slot)[0],
        }

    # ---------------------------------------------------------- navigation
    def goto(self, row: int) -> None:
        """Walk the cursor to `row` (down, then up: some rows are only
        reachable one way), reading `$64E5` after every step."""
        for step in (DOWN, UP):
            for _ in range(24):
                if self.cursor() == row:
                    return
                self.tap(step)
        if self.cursor() != row:
            raise InputError(f"cursor cannot reach row {row}; at {self.cursor()}, "
                             f"panel {self.rows()}")

    def fire(self, row: int | None = None) -> None:
        if row is not None:
            self.goto(row)
        self.tap(FIRE)

    def find_row(self, text: str, first: int = 0) -> int | None:
        want = _norm(text)
        for i, t in enumerate(self.rows()):
            if i >= first and want and want in _norm(t):
                return i
        return None

    def to_control(self) -> None:
        """Back to the CONTROL list from any panel state (`$64FB` = 0)."""
        for _ in range(4):
            sel = self.selected()
            if sel == 0:
                return
            if sel == 0x10:
                self.fire(0)            # [C $7639] row 0 of page 1 leaves
            elif sel == 8:
                self.fire(ROW_QUIT)     # [C $7673] row 18 of page 2 leaves
            else:
                self.fire(ROW_QUIT)     # GET list: back; order menu: QUIT
        if self.selected() != 0:
            raise InputError(f"could not leave the menu: $64FB={self.selected()}")

    def select(self, crew: int | str) -> bool:
        """Open a crew member's order menu. False when the game bounced the
        pick back to CONTROL (dead, asleep, collapsed: `$7720`)."""
        slot = self.slot(crew)
        if self.selected() == slot and self.peek(GETLIST)[0] == 0:
            return True
        self.to_control()
        self.fire(slot + 1)
        return self.selected() == slot

    def _need(self, crew: int | str) -> int:
        slot = self.slot(crew)
        if not self.select(slot):
            raise InputError(f"{self.crew_names()[slot - 1]} cannot be selected "
                             f"(loc ${self.loc(slot):02X}); the game bounced the pick")
        return slot

    # --------------------------------------------------------------- orders
    def move_options(self, crew: int | str) -> dict[int, int]:
        """{row: room id} of the "move to" rows now on the panel."""
        self._need(crew)
        rows = self.rows()
        return {r: self.peek(MOVE_ROOMS + r)[0] for r in range(3, 8) if rows[r].strip()}

    def move(self, crew: int | str, room: int | str) -> dict[str, int]:
        """Order a move to a directly connected room. Proof: `$64E6[slot]`
        = the room (bit 7 kept when in the ducts), `$64EE[slot]` > 0."""
        slot = self._need(crew)
        rid = self.room(room)
        opts = self.move_options(slot)
        for row, r in opts.items():
            if r == rid:
                self.fire(row)
                st = self.state(slot)
                if st["tgt"] & 0x7F != rid or st["tmr"] == 0:
                    raise InputError(f"MOVE fired on row {row} but cells say {st}")
                return st
        raise InputError(f"room {rid} is not offered; rows -> rooms {opts}, "
                         f"panel {self.rows()[3:8]}")

    def duct(self, crew: int | str) -> dict[str, int]:
        """Fire row 2, the duct entry/exit line (drawn only where the grille
        is off). Proof: `$64E6[slot]` = room + `$80` going in, room coming out."""
        slot = self._need(crew)
        if not self.rows()[2].strip():
            raise InputError("no duct line on row 2 (grille in place?)")
        self.fire(2)
        return self.state(slot)

    def choose(self, crew: int | str, text: str, first: int = 8) -> dict[str, int]:
        """Fire the order-menu row whose label contains `text`."""
        slot = self._need(crew)
        row = self.find_row(text, first)
        if row is None:
            raise InputError(f"no row reads {text!r}: {self.rows()}")
        self.fire(row)
        return self.state(slot)

    def held(self) -> tuple[int, int]:
        """(`$829A`, `$829B`): the selected crew member's two hands, `$FF` empty."""
        return self.peek(HAND1)[0], self.peek(HAND2)[0]

    def get_options(self, crew: int | str) -> dict[int, tuple[int, str]]:
        """Open GET ITEM and return {row: (item id, label)}. Leaves the list up."""
        slot = self._need(crew)
        row = self.find_row("GET ITEM")
        if row is None:
            raise InputError(f"no GET ITEM row (nothing here?): {self.rows()}")
        self.fire(row)
        if self.peek(GETLIST)[0] != 1:
            raise InputError(f"GET ITEM did not open ($64FC=0), slot {slot}")
        rows = self.rows()
        out = {}
        for r in range(2, 18):
            item = self.peek(ROOM_ITEMS + r - 2)[0]
            if item == 0xFF:
                break
            out[r] = (item, rows[r].strip())
        return out

    def get(self, crew: int | str, item: int | str | None = None) -> dict[str, Any]:
        """Pick an item up (by item id, by label text, or the first listed).
        Proof: `$82E3[item]` = slot + `$A0` or slot + `$80`."""
        slot = self._need(crew)
        opts = self.get_options(slot)
        pick = None
        for row, (iid, label) in opts.items():
            if item is None or item == iid or (
                    isinstance(item, str) and _norm(item) in _norm(label)):
                pick = (row, iid, label)
                break
        if pick is None:
            self.fire(ROW_QUIT)
            raise InputError(f"item {item!r} is not here: {opts}")
        self.fire(pick[0])
        at = self.peek(ITEM_AT + pick[1])[0]
        if at not in (slot + 0xA0, slot + 0x80):
            raise InputError(f"GET fired but $82E3[{pick[1]}] = ${at:02X}")
        return {"item": pick[1], "label": pick[2], "at": at, "hands": self.held(),
                "getlist": self.peek(GETLIST)[0]}

    def leave(self, crew: int | str) -> dict[str, Any]:
        """Fire LEAVE ITEM (row 12). Proof: a hand cell goes to `$FF` and that
        item's `$82E3` entry becomes the room (`drop_item $84FB`)."""
        slot = self._need(crew)
        before = self.held()
        self.fire(12)
        after = self.held()
        gone = [i for i, j in zip(before, after) if i != j and i != 0xFF]
        return {"before": before, "after": after, "dropped": gone,
                "at": [self.peek(ITEM_AT + i)[0] for i in gone], "loc": self.loc(slot)}

    def use(self, crew: int | str) -> dict[str, Any]:
        """Fire USE (row 10, `guard_829a_ff $8469`): with both hands full the
        two items change hands. Row 10 is reached from below (`$7C0C` skips it
        going down)."""
        slot = self._need(crew)
        before = self.held()
        self.fire(10)
        return {"before": before, "after": self.held(),
                "at": [self.peek(ITEM_AT + i)[0] for i in before if i != 0xFF],
                "slot": slot}

    def row14(self, crew: int | str) -> str:
        self._need(crew)
        return self.rows()[14].strip()

    def remove_grille(self, crew: int | str) -> dict[str, int]:
        """Fire REMVGRILLE (row 14). Proof: `$650C[slot]` = 1, `$64EE[slot]`
        > 0; when it runs out `$8676[room]` = 0."""
        slot = self._need(crew)
        if "GRILLE" not in _norm(self.rows()[14]):
            raise InputError(f"row 14 reads {self.rows()[14]!r}, not REMVGRILLE")
        self.fire(14)
        st = self.state(slot)
        if st["pending"] != 1 or st["tmr"] == 0:
            raise InputError(f"REMVGRILLE fired but cells say {st}")
        st["grille"] = self.peek(GRILLE + st["loc"])[0]
        return st

    def attack(self, crew: int | str) -> dict[str, int]:
        """Fire ATTACK (row 14 while `$064E` = `$81`). Proof: `$650C[slot]`
        = 2 (`$48F4`) or 3 (`$541F`), `$64EE[slot]` > 0."""
        slot = self._need(crew)
        if self.peek(0x064E)[0] != 0x81:
            raise InputError(f"row 14 reads {self.rows()[14]!r}, not ATTACK "
                             "(nothing to attack in the room)")
        self.fire(14)
        st = self.state(slot)
        if st["pending"] not in (2, 3) or st["tmr"] == 0:
            raise InputError(f"ATTACK fired but cells say {st}")
        return st

    def special(self, crew: int | str, row: int = 16) -> dict[str, Any]:
        """Fire the room's special option (row 16; in CORRIDOR 6 rows 16 and
        17 are the two airlocks, `$5918`). `$64D0` says which option the room
        has: 1 scuttle/override, 2 airlocks, 3 hypersleep, 5 launch, 6 fight
        fire. Returns the cells each one writes."""
        slot = self._need(crew)
        rows = self.rows()
        if not rows[row].strip():
            raise InputError(f"no special option on row {row} (loc {self.loc(slot)}): "
                             f"rows 13-17 {rows[13:18]}")
        option = self.peek(0x64D0)[0]
        self.fire(row)
        return {"label": (rows[16].strip() + " / " + rows[17].strip()),
                "option": option, "after_64D0": self.peek(0x64D0)[0],
                "scuttle_armed": self.peek(0x64CF)[0], "count_657B": self.peek(0x657B)[0],
                "airlocks": tuple(self.peek(0x5751, 2)),
                "asleep": self.peek(0x64D1 + slot)[0], "loc": self.loc(slot),
                "selected": self.selected(), "message": self.message(),
                "launch_refused": list(self.launch_refused),
                "launch_accepted": self.launch_accepted,
                "rows_after": (self.rows()[16].strip() + " / " + self.rows()[17].strip())}

    def message(self) -> str:
        """The bottom screen line (`$07C0`, 40 columns), where Mother answers."""
        return _text(self.m.peek(0x07C0, 40)).strip()

    def walk(self, crew: int | str, rooms: list[int | str],
             max_passes: int = 400) -> list[int]:
        """`move` through `rooms` one hop at a time, waiting for each arrival
        (`$7935[slot]`). Returns the passes each hop took; raises if one
        never arrives (the member died, or was stopped)."""
        slot = self.slot(crew)
        took = []
        for room in rooms:
            rid = self.room(room)
            self.move(slot, rid)
            n = self.wait_until(lambda: self.loc(slot) == rid
                                and self.peek(TMR + slot)[0] == 0, max_passes)
            if n < 0:
                raise InputError(f"slot {slot} never reached room {rid}: {self.state(slot)}")
            took.append(n)
        return took

    # ------------------------------------------------------------ the view
    def deck(self, n: int) -> int:
        """Show deck 0 upper / 1 middle / 2 lower. Proof: `$402A` = n."""
        self.to_control()
        self.fire(13 + n)
        got = self.peek(DECK)[0]
        if got != n:
            raise InputError(f"deck row {13 + n} fired but $402A = {got}")
        return got

    def indicate(self, room: int | str) -> dict[str, int]:
        """INDICATE LOCATION for a room. Proof: `$64F7` = the room, `$64BE`
        = 1 (marker on), `$402A` = the room's deck. Leaves the list up."""
        rid = self.room(room)
        if not 0 <= rid <= 33:
            raise InputError(f"room {rid} is not on either list (rooms 0-33 only: "
                             "page 2's row 18 is the way out, so NARCISSUS has no row)")
        self.to_control()
        self.fire(10)
        if self.selected() != 0x10:
            raise InputError(f"indicate did not open: $64FB={self.selected()}")
        if rid >= 17:
            self.fire(ROW_QUIT)         # [C $7673] flip to page 2, cursor 0
            if self.selected() != 8:
                raise InputError(f"page 2 did not open: $64FB={self.selected()}")
            self.fire(rid - 16)
        else:
            self.fire(rid + 1)
        return {"room": self.peek(0x64F7)[0], "marker": self.peek(0x64BE)[0],
                "deck": self.peek(DECK)[0], "selected": self.selected()}


def selftest() -> int:
    """Order RIPLEY (slot 3, in COMMDCENTR) to CORRIDOR 1 and watch it happen."""
    d = Driver(k=0)
    slot = d.slot("ripley")
    print(f"start    : $64FB={d.selected()} cursor={d.cursor()} "
          f"RIPLEY loc={d.loc(slot)} cells={d.state(slot)}")
    ok = d.select(slot)
    print(f"select   : $64FB={d.selected()} ({'ok' if ok else 'BOUNCED'}) "
          f"move rows -> rooms {d.move_options(slot)}")
    st = d.move(slot, "corridor_1")
    print(f"MOVE     : $64E6[{slot}]={st['tgt']} $64EE[{slot}]={st['tmr']} "
          f"$650C[{slot}]={st['pending']} (pass {d.passes})")
    waited = d.wait_until(lambda: d.loc(slot) == 8, 400)
    print(f"arrived  : $7935[{slot}]={d.loc(slot)} after {waited} passes; "
          f"cells={d.state(slot)}")
    good = ok and st["tgt"] == 8 and waited >= 0 and d.loc(slot) == 8
    print("PASS" if good else "FAIL")
    return 0 if good else 1


if __name__ == "__main__":
    if not ao.available():
        print("oracle, snapshot or ROMs missing; nothing run")
        sys.exit(0)
    sys.exit(selftest())
