"""The Alien's move chooser, original against remake, case by case.

For every state the chooser can start from - room x duct flag x grille byte
x hunt latch - and every first roll with three follow-up roll streams, the
original's own routine runs in the oracle (`Machine.call(0x89B4)`, with
`rng $888F` trapped to hand out the scripted rolls) and the remake's
`alien._begin_action` gets the same rolls. Compared: the target `$64E6`
(room and duct bit), the timer `$64EE` and how many rolls each consumed.

Shape (for `tools/diff_pool.py`, see the `c64-oracle-core` skill):

* ``GRIDS[name]()`` regenerates the same case stream every time;
* ``sweep(cases, orig=None) -> (n, bad)`` checks the cases it is given and
  returns how many it checked and the differing ones;
* ``MUTANTS[name]()`` breaks the remake on purpose, to prove the sweep sees it.

    python tools/diff_pool.py diff_chooser              # all cores
    python tools/diff_pool.py diff_chooser --serial     # one process

Needs the oracle (see `tools/oracle/alien_oracle.py`); nothing it reads or
writes is committed.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "oracle"))
sys.path.insert(0, str(ROOT / "src"))

import alien_oracle as ao  # noqa: E402

#: Rolls one decision may draw before it is called a loop.
LIMIT = 200

#: room, duct, grille, hunt, first, s, crew (-1 nobody aboard; 0 or 1: one
#: healthy crew member in the Alien's room, on the surface or in the duct)
Case = tuple[int, int, int, int, int, int, int]


def _stream(first: int, s: int) -> Iterator[int]:
    """The first roll, then a fixed sequence that visits all 16 values."""
    i = 0
    yield first
    while True:
        yield (first * 7 + 3 + s * 5 + i * (3, 5, 11)[s]) & 0x0F
        i += 1


def _grille_template() -> list[int]:
    """`$869A`: the table new-game init copies into `$8676` (`$65DB`)."""
    return list(ao.machine(0).peek(0x869A, 35))


def chooser_cases() -> Iterator[Case]:
    """Every start state the game can be in (a grille byte of 1 only where
    init puts one; the duct tables stop at room 33)."""
    from alien_remake.core import gamedata_snapshot as gd

    template = _grille_template()
    for room in range(35):
        for duct in (0, 1):
            if duct and room >= len(gd.DUCT_NEIGHBOURS[0]):
                continue
            for grille in (0, 1):
                if grille and template[room] == 0:
                    continue
                for hunt in (0, 1):
                    for first in range(16):
                        for s in range(3):
                            yield (room, duct, grille, hunt, first, s, -1)


def redecide_cases() -> Iterator[Case]:
    """`alien_apply_move $8C6B` (DISC-334): one crew member with health 6 in
    the Alien's room, on its duct flag or the other one."""
    template = _grille_template()
    for room in (4, 6, 8, 9, 12, 13, 26):
        for duct in (0, 1):
            for crew in (0, 1):
                for grille in (0, 1):
                    if grille and template[room] == 0:
                        continue
                    for first in range(16):
                        for s in range(3):
                            yield (room, duct, grille, 0, first, s, crew)


GRIDS: dict[str, Callable[[], Iterator[Case]]] = {
    "chooser": chooser_cases, "redecide": redecide_cases,
}


class _Exhausted(Exception):
    pass


class _Rolls:
    def __init__(self, gen: Iterator[int]) -> None:
        self.gen, self.used = gen, 0

    def randrange(self, n: int) -> int:
        assert n == 16
        if self.used >= LIMIT:
            raise _Exhausted
        self.used += 1
        return next(self.gen)

    def choice(self, seq: Any) -> Any:
        raise AssertionError("compass fallback used on the real ship")


class _Original:
    """The original's chooser, callable per case."""

    def __init__(self) -> None:
        self.m = m = ao.machine(0)
        self.st: dict[str, Any] = {}

        def rng_trap(mm: Any) -> None:
            self.st["n"] += 1
            if self.st["n"] > LIMIT:
                mm.cpu.pc = mm.CALL_SENTINEL
                return
            mm.cpu.a = next(self.st["gen"])
            mm.rts()

        m.add_trap(0x888F, rng_trap)
        self.s0 = m.cpu.s

    def run(self, case: Case) -> dict[str, Any]:
        room, duct, grille, hunt, first, s, crew = case
        m = self.m
        m.cpu.s = self.s0
        m.poke(0x7935, room); m.poke(0x6501, duct); m.poke(0x8676 + room, grille)
        m.poke(0x64B4, hunt); m.poke(0x64E6, room | (0x80 if duct else 0))
        m.poke(0x64EE, 0)
        for slot in range(1, 8):               # nobody aboard: no $8C72 re-decide
            m.poke(0x7935 + slot, 0xFE)
        if crew >= 0:                          # slot 1 in the Alien's room, hp 6
            m.poke(0x7935 + 1, room); m.poke(0x6501 + 1, crew); m.poke(0x7D45 + 1, 6)
        self.st.update(gen=_stream(first, s), n=0)
        ok = m.call(0x89B4, max_frames=20) and self.st["n"] <= LIMIT
        return {"ok": ok, "tgt": m.peek(0x64E6)[0], "tmr": m.peek(0x64EE)[0],
                "n": self.st["n"], "hunt1": m.peek(0x64B4)[0]}


def _remake(sim: Any, case: Case) -> dict[str, Any]:
    from alien_remake.core import alien as A
    from alien_remake.core import gamedata_snapshot as gd

    from alien_remake.core.crew import CrewMember, Role
    from alien_remake.core.state import GameState

    room, duct, grille, hunt, first, s, crew = case
    slug = gd.ROOM_SLUGS
    g = next((x for x in sim.ship.grilles if x.room_id == slug[room]), None)
    saved = g.is_open if g else None
    if g:
        g.is_open = grille == 0
    al = A.Alien(room_id=slug[room], in_duct=bool(duct), hunting=bool(hunt))
    rolls = _Rolls(_stream(first, s))
    try:
        state = None
        if crew >= 0:
            c = CrewMember("dallas", "Dallas", Role.CAPTAIN, slug[room])
            c.in_duct, c.health = bool(crew), 6
            state = GameState(crew={"dallas": c})
        A._begin_action(sim.ship, al, rolls, state)
        ok = True
    except _Exhausted:
        ok = False
    finally:
        if g:
            g.is_open = saved
    if al.dest_id is None:
        tgt = room | (0x80 if al.in_duct else 0)
    else:
        tgt = slug.index(al.dest_id) | (0x80 if al.dest_in_duct else 0)
    return {"ok": ok, "tgt": tgt, "tmr": al.timer, "n": rolls.used, "hunt1": int(al.hunting)}


def cause(case: Case, why: list[str]) -> str:
    """Which known difference a mismatch is (todo.md boxes), else 'other'."""
    room, duct, grille, hunt, first, s, crew = case
    if room == 34 and not duct and grille == 0:
        return "N2: NARCISSUS with grille byte 0 (a state play does not reach)"
    if duct and hunt:
        return "A7: $8A86-$8A90 hunt latch refuses to emerge in the ducts"
    if not duct and grille and hunt:
        return "A7: $89CB-$89CE hunt latch, grille shut: roll 15 re-rolled"
    return "other"


def sweep(cases: Iterable[Case], orig: _Original | None = None) -> tuple[int, list[dict[str, Any]]]:
    """Check each case on both sides; return (checked, differing)."""
    orig = orig if orig is not None else _Original()
    sim = ao.seed_remake(0, ao.read_cells(orig.m))
    n, bad = 0, []
    for case in cases:
        n += 1
        o, r = orig.run(case), _remake(sim, case)
        why = [w for w, differs in (
            ("rom-loop", not o["ok"]), ("remake-loop", not r["ok"]),
            ("rolls-consumed", o["n"] != r["n"]),
            ("room", (o["tgt"] & 0x7F) != (r["tgt"] & 0x7F)),
            ("duct-bit", (o["tgt"] & 0x80) != (r["tgt"] & 0x80)),
            ("timer", o["tmr"] != r["tmr"]),
            ("latch-after", o["hunt1"] != r["hunt1"])) if differs]
        if why:
            bad.append({"case": list(case), "why": why, "cause": cause(case, why),
                        "rom": o, "remake": r})
    return n, bad


def _mutant_duct_timer() -> None:
    """The duct-entry timer one pass long (`$89E0 LDA #$28` -> 41)."""
    from alien_remake.core import constants
    constants.ALIEN_DUCT_TICKS = 41


def _mutant_band_bounds() -> None:
    """The grille-shut route bands shifted by one (3/6/9/12 -> 4/7/10/13)."""
    from alien_remake.core import constants
    constants.ROUTE_BAND_BOUNDS_GRILLE_SHUT = tuple(
        b + 1 for b in constants.ROUTE_BAND_BOUNDS_GRILLE_SHUT)


def _mutant_no_redecide() -> None:
    """The remake before DISC-334: no `$8C72` re-decide."""
    from alien_remake.core import alien
    alien._crew_with_alien = lambda state, a: False


MUTANTS: dict[str, Callable[[], None]] = {
    "duct_timer": _mutant_duct_timer,
    "band_bounds": _mutant_band_bounds,
    "no_redecide": _mutant_no_redecide,
}
