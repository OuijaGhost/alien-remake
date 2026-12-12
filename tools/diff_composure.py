"""`init_char_turn $4784`, original against remake, case by case.

Each case lays out the seven crew (room, duct flag, health, composure, the
"just collapsed" flag `$64A9`), picks an actor and calls the original's
`$4784` in the oracle with `$64B1` = the actor. The remake gets the same
layout and `Simulation.char_turn_started`. Compared: the actor's cached
effective composure `$6571,Y` (surfaced actors only - in a duct the ROM leaves
it alone), every slot's composure `$7D55`, and every `$64A9` flag.
The tracker readings `$656E`/`$656F` vary too: none (`$FF`), a room, or a
room read from a duct (+`$80`), for `$4856-$4870`'s +1 (DISC-348).

    python tools/diff_pool.py diff_composure
"""

from __future__ import annotations

import random
import sys
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "oracle"))
sys.path.insert(0, str(ROOT / "src"))

import alien_oracle as ao  # noqa: E402

#: (actor slot, per slot 1-7: (room, duct, health, composure, flag),
#:  tracker readings $656E/$656F as raw bytes: room, room+$80 or $FF)
Case = tuple[int, tuple[tuple[int, int, int, int, int], ...], tuple[int, int]]
ROOMS = (6, 8, 27, 12)
N_CASES = 6000


def turn_cases() -> Iterator[Case]:
    rng = random.Random(1984)
    for _ in range(N_CASES):
        slots = []
        for _slot in range(7):
            health = rng.choice((0, 1, 2, 3, 4, 5, 6))
            flag = int(health < 2 and rng.random() < 0.5)
            slots.append((rng.choice(ROOMS), int(rng.random() < 0.15), health,
                          rng.randrange(11), flag))
        live = [i + 1 for i, s in enumerate(slots) if s[2] >= 2]
        if not live:
            continue
        readings = tuple(rng.choice((0xFF, 0xFF, rng.choice(ROOMS), rng.choice(ROOMS) + 0x80))
                         for _ in range(2))
        yield (rng.choice(live), tuple(slots), readings)


GRIDS: dict[str, Callable[[], Iterator[Case]]] = {"turn": turn_cases}


class _Original:
    def __init__(self) -> None:
        self.m = ao.machine(0)
        self.s0 = self.m.cpu.s
        # End the call once `$6571` is written (`$4846`) or the duct path
        # leaves (`$48AE`): what follows is display work.
        for pc in (0x4846, 0x48AE):
            self.m.add_trap(pc, self._done)

    @staticmethod
    def _done(mm: Any) -> None:
        mm.cpu.pc = mm.CALL_SENTINEL

    def run(self, case: Case) -> dict[str, Any]:
        actor, slots, readings = case
        m = self.m
        m.cpu.s = self.s0
        for i, (room, duct, health, comp, flag) in enumerate(slots, start=1):
            m.poke(0x7935 + i, room); m.poke(0x6501 + i, duct)
            m.poke(0x7D45 + i, health); m.poke(0x7D55 + i, comp)
            m.poke(0x64A9 + i, flag); m.poke(0x6571 + i, 0xEE)
        m.poke(0x656E, readings[0]); m.poke(0x656F, readings[1])
        m.poke(0x64B1, actor)
        ok = m.call(0x4784, max_frames=5)
        return {"ok": bool(ok), "eff": m.peek(0x6571 + actor)[0],
                "comp": list(m.peek(0x7D56, 7)), "flags": list(m.peek(0x64AA, 7))}


def _remake(case: Case) -> dict[str, Any]:
    from alien_remake.core import gamedata_snapshot as gd
    from alien_remake.core.alien import Alien
    from alien_remake.core.crew import ROSTER, CrewMember
    from alien_remake.core.sim import Simulation
    from alien_remake.core.state import GameState

    actor, slots, readings = case
    crew = {}
    for (cid, name, role), (room, duct, health, comp, _flag) in zip(ROSTER, slots):
        c = CrewMember(cid, name, role, gd.ROOM_SLUGS[room])
        c.in_duct, c.health, c.fear = bool(duct), health, comp
        c.alive = health >= 2
        c.composure_cache = 0xEE
        crew[cid] = c
    state = GameState(crew=crew, alien=Alien(room_id=None))
    state.just_collapsed = {ROSTER[i][0] for i, s in enumerate(slots) if s[4]}
    state.tracker_readings = [(gd.ROOM_SLUGS[r & 0x7F], bool(r & 0x80))
                              for r in readings if r != 0xFF]
    sim = Simulation(state=state, rng=random.Random(0))
    actor_id = ROSTER[actor - 1][0]
    sim.char_turn_started(actor_id)
    ids = [cid for cid, _, _ in ROSTER]
    return {"ok": True, "eff": crew[actor_id].composure_cache,
            "comp": [crew[i].fear for i in ids],
            "flags": [int(i in state.just_collapsed) for i in ids]}


def sweep(cases: Iterable[Case], orig: _Original | None = None) -> tuple[int, list[dict[str, Any]]]:
    orig = orig if orig is not None else _Original()
    n, bad = 0, []
    for case in cases:
        n += 1
        o, r = orig.run(case), _remake(case)
        actor_surfaced = not case[1][case[0] - 1][1]
        why = [w for w, differs in (
            ("rom-call", not o["ok"]),
            ("effective", actor_surfaced and o["eff"] != r["eff"]),
            ("composure", o["comp"] != r["comp"]),
            ("flags", o["flags"] != r["flags"])) if differs]
        if why:
            bad.append({"case": [case[0], [list(s) for s in case[1]], list(case[2])], "why": why,
                        "cause": ",".join(why), "rom": o, "remake": r})
    return n, bad


def _mutant_no_bodies() -> None:
    """The old model: dead crew (health < 2) add nothing."""
    from alien_remake.core import constants
    constants.COMPANION_SUPPORT_MIN_HEALTH = 0


MUTANTS: dict[str, Callable[[], None]] = {"no_bodies": _mutant_no_bodies}
