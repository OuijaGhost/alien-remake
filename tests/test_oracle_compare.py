"""The original against the remake, run as tests - **Z2**.

Each test calls the original's own routine in the in-process C64 oracle
(`tools/oracle/alien_oracle.py`) and the remake's port on the same state.
They need the oracle package, a snapshot taken in play and the C64 ROMs, none
of which the repository carries (nothing disk- or ROM-derived is committed),
so the module **skips** wherever they are absent - CI included. Point
`ALIEN_VSF`, `C64_ROMS` and `C64ORACLE_SRC` at them to run it elsewhere.

The full sweeps stay in `tools/` (`diff_pool.py diff_rating`, the
`alien_oracle.py record`/`gate` pair); these are the cheap, deterministic
slices of them.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools" / "oracle"))
sys.path.insert(0, str(ROOT / "tools"))

import alien_oracle as ao  # noqa: E402

pytestmark = pytest.mark.skipif(
    not ao.available(), reason="oracle, snapshot or C64 ROMs not present"
)


def test_the_competence_rating_matches_select_outcome() -> None:
    """DISC-351/352: `select_outcome $60A9` against `competence_rating`."""
    import itertools

    import diff_rating

    cases = list(itertools.islice(diff_rating.ending_cases(), 200))
    n, bad = diff_rating.sweep(cases)
    assert n == 200
    assert not bad, bad[:3]


def test_catching_jones_matches_878c() -> None:
    """DISC-353: every slot, catcher and roll."""
    from alien_remake.core.crew import ROSTER
    from alien_remake.core.items import ItemInstance
    from alien_remake.core.sim import Simulation

    m = ao.machine(0)
    s0 = m.cpu.s
    roll = [0]

    def rng(mm: Any) -> None:
        mm.cpu.a = roll[0]
        mm.rts()

    m.add_trap(0x888F, rng)

    class Fixed:
        def __init__(self, r: int) -> None:
            self.r = r

        def randrange(self, n: int) -> int:
            return self.r

    bad = []
    for slot in range(1, 8):
        for code, itype in ((0x10, "net"), (0x11, "cat_box"), (0x05, "incineratr")):
            for r in range(16):
                m.cpu.s = s0
                m.poke(0x64FB, slot)
                m.poke(0x829A, code)
                m.poke(0x6580, 1)
                roll[0] = r
                m.call(0x878C, max_frames=5)
                rom = m.peek(0x6580)[0] == 0
                sim = Simulation(rng=random.Random(0))
                sim.rng = Fixed(r)  # type: ignore[assignment]
                cid = ROSTER[slot - 1][0]
                crew = sim.state.crew[cid]
                crew.alive, crew.health = True, 6
                sim.state.jones_room_id = crew.room_id
                sim.state.items["probe"] = ItemInstance("probe", itype, None, cid)
                crew.carried[:] = ["probe"]
                if sim._catch_jones(cid) != rom:
                    bad.append((slot, itype, r, rom))
    assert not bad, bad[:5]


def test_fight_fire_matches_5889() -> None:
    """DISC-360: the first held object, the 8-10 gate and the charge."""
    from alien_remake.core import gamedata_snapshot as gd
    from alien_remake.core.crew import ROSTER
    from alien_remake.core.sim import Simulation

    rng = random.Random(8)
    m = ao.machine(0)
    s0 = m.cpu.s
    m.add_trap(0x561E, lambda mm: mm.rts())
    ids = list(Simulation(rng=random.Random(0)).state.items)
    bad = []
    for _ in range(150):
        slot = rng.randrange(1, 8)
        room = rng.choice((6, 8, 17, 18, 19, 27))
        held = sorted(rng.sample(range(20), rng.choice((0, 1, 1, 2, 3))))
        floor = sorted(rng.sample([i for i in range(20) if i not in held],
                                  rng.choice((0, 1, 2))))
        charges = {x: rng.choice((0, 1, 2, 5)) for x in (8, 9, 10)}
        m.cpu.s = s0
        m.poke(0x64FB, slot)
        m.poke(0x7935 + slot, room)
        for i in range(20):
            m.poke(0x82E3 + i, 0xA0 + slot if i in held else (room if i in floor else 0xC8))
        for x, c in charges.items():
            m.poke(0x4B37 + x, c)
        m.poke(0x651C + room, 1)
        m.call(0x5889, max_frames=5)
        rom = (m.peek(0x651C + room)[0], [m.peek(0x4B37 + x)[0] for x in charges])

        sim = Simulation(rng=random.Random(0))
        cid = ROSTER[slot - 1][0]
        crew = sim.state.crew[cid]
        crew.alive, crew.health, crew.room_id = True, 6, gd.ROOM_SLUGS[room]
        for c in sim.state.crew.values():
            c.carried[:] = []
        for k, (iid, it) in enumerate(sim.state.items.items()):
            it.holder = cid if k in held else None
            it.room_id = None if k in held else (
                gd.ROOM_SLUGS[room] if k in floor else "nowhere")
            if k in held:
                crew.carried.append(iid)
            if k in charges:
                it.uses_left = charges[k]
        sim.state.room_alarm[gd.ROOM_SLUGS[room]] = True
        sim._fight_fire(cid)
        rem = (int(gd.ROOM_SLUGS[room] in sim.state.room_alarm),
               [sim.state.items[ids[k]].uses_left for k in charges])
        if rem != rom:
            bad.append((slot, room, held, floor, charges, rom, rem))
    assert not bad, bad[:3]


def test_the_seeded_remake_starts_from_the_snapshot() -> None:
    """The comparison's own footing: the remake seeded from the snapshot's
    cells reads those cells back."""
    cells = ao.head_cells(0)
    sim = ao.seed_remake(0, cells)
    assert sim is not None
    assert sim.state.alien is not None
