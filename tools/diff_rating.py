"""The COMPETENCE RATING, original against remake, case by case.

Each case pokes an ending state - the Alien's wound cell and location, the
launch flag `$64E3`, the ship flag `$64CF`, the android's slot, each crew
member's health, composure and location, and the room damage `$653F` - and
calls the original's `select_outcome $60A9` in the oracle, stopping at `$628D`
once `$6411` holds the final score (before the two-digit render). `delay`
(`$561E`) is short-cut. The remake gets the same state and
`scoring.competence_rating`.

    python tools/diff_pool.py diff_rating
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

N_CASES = 4000
NARCISSUS = 0x22


def ending_cases() -> Iterator[dict[str, Any]]:
    rng = random.Random(1979)
    for _ in range(N_CASES):
        rooms = (6, 8, 27, NARCISSUS, 32)
        yield {
            "alien_dmg": rng.choice((0, 3, 12, 49, 50, 60, 100)),
            "alien_loc": rng.choice(rooms),
            "launched": int(rng.random() < 0.3),
            "ship": int(rng.random() < 0.5),
            "android": rng.randrange(1, 8),
            "crew": [(rng.choice((0, 1, 2, 3, 4, 5, 6)), rng.randrange(11),
                      rng.choice(rooms)) for _ in range(7)],
            "damage": [rng.choice((0, 0, 0, 2, 6, 16)) for _ in range(34)],
        }


GRIDS: dict[str, Callable[[], Iterator[dict[str, Any]]]] = {"ending": ending_cases}


class _Original:
    def __init__(self) -> None:
        self.m = m = ao.machine(0)
        self.s0 = m.cpu.s
        self.score: list[int] = []
        m.add_trap(0x561E, lambda mm: mm.rts())               # delay
        def done(mm: Any) -> None:
            self.score.append(mm.peek(0x6411)[0])
            mm.cpu.pc = mm.CALL_SENTINEL
        m.add_trap(0x628D, done)

    def run(self, case: dict[str, Any]) -> dict[str, Any]:
        m = self.m
        m.cpu.s = self.s0
        m.poke(0x7D45, case["alien_dmg"]); m.poke(0x7935, case["alien_loc"])
        m.poke(0x64E3, case["launched"]); m.poke(0x64CF, case["ship"])
        m.poke(0x64C3, case["android"])
        for i, (hp, comp, loc) in enumerate(case["crew"], start=1):
            m.poke(0x7D45 + i, hp); m.poke(0x7D55 + i, comp); m.poke(0x7935 + i, loc)
            m.poke(0x6501 + i, 0)
        for r, d in enumerate(case["damage"]):
            m.poke(0x653F + r, d)
        self.score.clear()
        ok = m.call(0x60A9, max_frames=200)
        return {"ok": bool(ok) and bool(self.score), "score": self.score[0] if self.score else None}


def _remake(case: dict[str, Any]) -> int:
    from alien_remake.core import gamedata_snapshot as gd
    from alien_remake.core.alien import Alien
    from alien_remake.core.crew import ROSTER, CrewMember
    from alien_remake.core.scoring import competence_rating
    from alien_remake.core.state import GamePhase, GameState

    slug = gd.ROOM_SLUGS
    crew = {}
    for (cid, name, role), (hp, comp, loc) in zip(ROSTER, case["crew"]):
        c = CrewMember(cid, name, role, slug[loc], health=hp, fear=comp)
        c.alive = hp >= 2
        crew[cid] = c
    state = GameState(
        phase=GamePhase.LOST, crew=crew,
        alien=Alien(room_id=slug[case["alien_loc"]], damage=case["alien_dmg"]),
        android_id=ROSTER[case["android"] - 1][0],
        ship_destructing=bool(case["ship"]),
        narcissus_launched=bool(case["launched"]),
        room_damage={slug[r]: d for r, d in enumerate(case["damage"]) if d},
    )
    # The ROM prints two digits; compare the raw score before that wrap.
    return competence_rating(state)


def sweep(cases: Iterable[dict[str, Any]], orig: _Original | None = None) -> tuple[int, list[dict[str, Any]]]:
    orig = orig if orig is not None else _Original()
    n, bad = 0, []
    for case in cases:
        n += 1
        o = orig.run(case)
        r = _remake(case)
        if not o["ok"] or o["score"] is None or (o["score"] % 100) != r:
            bad.append({"case": case, "rom": o, "remake": r,
                        "cause": "rom-call" if not o["ok"] else "score"})
    return n, bad


def _mutant_old_base() -> None:
    """The rating before DISC-352: no health rewrite before the count."""
    from alien_remake.core import scoring
    real = scoring._select_outcome

    def keep_health(state):  # type: ignore[no-untyped-def]
        base, flag, _ = real(state)
        return base, flag, {c.id: c.health for c in state.crew.values()}
    scoring._select_outcome = keep_health  # type: ignore[assignment]


MUTANTS: dict[str, Callable[[], None]] = {"no_health_rewrite": _mutant_old_base}
