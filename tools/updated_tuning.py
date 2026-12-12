"""How hard is UPDATED to win, and which settings put it in DEC-044's band?

Plays the UPDATED preset's actual game (random Alien start, random opening
death, random android, the patient Jones catch, the breach gates on) with two
players and a grid of UPDATED's own tunables:

* ``naive``: `winnability_sweep`'s hunter - each crew member arms and walks at
  the Alien on their own.
* ``squad``: a plan a player would actually follow. Everyone arms (the harpoon,
  lasers and incinerators first), the three steadiest armed crew hunt the
  Alien **together** - they wait for each other in the room next to it and go
  in as a group, so the companion-support term holds their composure - and
  only swing when two or more are in the room; anyone shaken (effective
  composure 1 or less) or hurt (health 2 or less) falls back to a reserve
  pair in a quiet room, and an armed reserve takes their place. It respects
  the breach gates (moves the fight on before a hit would hole the room).

Both read the Alien's position directly, as a player with a working tracker
and the alarms would roughly know it - an upper bound on information, so the
rates are what a good player could get, not a beginner.

    python tools/updated_tuning.py [seeds] [--jobs N]

Writes out/tuning/updated_tuning.json.
"""
from __future__ import annotations

import argparse
import itertools
import json
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from alien_remake.core import constants as K  # noqa: E402
from alien_remake.core.modes import (  # noqa: E402
    AlienStart, AndroidVariant, DeathVariant, GameMode, JonesCatch,
)
from alien_remake.core.orders import Order, OrderType  # noqa: E402
from alien_remake.core.sim import Simulation  # noqa: E402
from alien_remake.core.state import GamePhase  # noqa: E402

import winnability_sweep as ws  # noqa: E402

WEAPON_RANK = {"harpn_gun": 0, "laser_pist": 1, "incineratr": 2,
               "elctrc_prd": 3, "spanner": 4}
CAP = 8000          # ~17 minutes of play at 7.9 passes a second


def updated_sim(seed: int) -> Simulation:
    return Simulation(
        mode=GameMode.FULL, rng=random.Random(seed),
        death_variant=DeathVariant.RANDOM, alien_start=AlienStart.RANDOM,
        jones_catch=JonesCatch.PATIENT, android_variant=AndroidVariant.RANDOM,
        weapon_breach_gates=True,
    )


def _held_weapon(sim: Simulation, cid: str):  # type: ignore[no-untyped-def]
    held = [i for i in sim.state.items.values()
            if i.holder == cid and i.type_id in WEAPON_RANK
            and (i.uses_left is None or i.uses_left > 0)]
    return min(held, key=lambda i: WEAPON_RANK[i.type_id]) if held else None


def _path_len(sim: Simulation, a: str, b: str) -> int:
    from alien_remake.core.map import shortest_room_path
    if a == b:
        return 0
    p = shortest_room_path(sim.ship, a, b)
    return len(p) if p else 99


def _quiet_room(sim: Simulation, alien_room: str | None, near: str) -> str:
    """A room at least three doors from the Alien, closest to `near`."""
    best, best_d = near, 999
    for r in sim.ship.rooms:
        if r == "narcissus":
            continue
        if alien_room is not None and _path_len(sim, r, alien_room) < 3:
            continue
        d = _path_len(sim, near, r)
        if d < best_d:
            best, best_d = r, d
    return best


def squad_orders(sim: Simulation) -> list[Order]:
    st = sim.state
    alien = st.alien
    if alien is None or not alien.alive:
        return []
    busy = {o.crew_id for o in sim._orders}
    able = [c for c in st.crew.values()
            if c.alive and c.awake and not c.in_duct and c.room_id is not None]
    orders: list[Order] = []

    def fit(c) -> bool:  # type: ignore[no-untyped-def]
        return c.health > 2 and sim.effective_composure(c) > 1

    armed = [c for c in able if _held_weapon(sim, c.id) is not None and fit(c)]
    armed.sort(key=lambda c: (-sim.effective_composure(c), -c.health))
    squad = armed[:3]
    squad_ids = {c.id for c in squad}
    target = alien.room_id if not alien.in_duct else None
    # Reserve room: quiet, near the first reserve member.
    reserve = [c for c in able if c.id not in squad_ids]
    rally = _quiet_room(sim, alien.room_id, reserve[0].room_id) if reserve else None

    for c in able:
        if c.id in busy:
            continue
        if c.id in squad_ids:
            if target is None:
                continue                             # in the ducts: hold
            if c.room_id == target:
                mates = sum(1 for m in squad if m.room_id == target)
                if mates >= 2:
                    w = _held_weapon(sim, c.id)
                    gate, amount = ws._room_gate_and_amount(w.type_id)
                    if st.room_damage.get(target, 0) + amount >= gate:
                        safe = ws._nearest_safe_room(st, sim.ship, target, gate, amount)
                        if safe is not None:
                            orders.append(Order(c.id, OrderType.MOVE_TO, safe))
                        continue
                    orders.append(Order(c.id, OrderType.ATTACK))
                continue                             # wait in there for a mate
            # Move as a group: everyone to the room next to the Alien first,
            # then in together once the squad is gathered there.
            path = None
            from alien_remake.core.map import shortest_room_path
            path = shortest_room_path(sim.ship, c.room_id, target)
            if not path or len(path) < 2:
                continue
            staging = path[-2]
            gathered = sum(1 for m in squad
                           if m.room_id in (staging, target)) >= min(2, len(squad))
            dest = target if (c.room_id == staging and gathered) else staging
            if dest != c.room_id:
                orders.append(Order(c.id, OrderType.MOVE_TO, dest))
            continue
        # Not in the squad: get a weapon if unarmed and one is in reach,
        # otherwise sit with the reserve.
        if _held_weapon(sim, c.id) is None and fit(c):
            here = [i for i in st.items.values()
                    if i.room_id == c.room_id and i.type_id in WEAPON_RANK]
            if here:
                best = min(here, key=lambda i: WEAPON_RANK[i.type_id])
                orders.append(Order(c.id, OrderType.GET_ITEM, best.id))
                continue
            loose = [i for i in st.items.values()
                     if i.room_id and i.holder is None and i.type_id in WEAPON_RANK
                     and i.room_id != "narcissus"]
            if loose:
                near = min(loose, key=lambda i: (_path_len(sim, c.room_id, i.room_id),
                                                 WEAPON_RANK[i.type_id]))
                if _path_len(sim, near.room_id, alien.room_id or near.room_id) >= 2:
                    orders.append(Order(c.id, OrderType.MOVE_TO, near.room_id))
                    continue
        if rally is not None and c.room_id != rally:
            orders.append(Order(c.id, OrderType.MOVE_TO, rally))
    return orders


def naive_orders(sim: Simulation) -> list[Order]:
    st = sim.state
    alien = st.alien
    if alien is None or not alien.alive or not alien.room_id:
        return []
    busy = {o.crew_id for o in sim._orders}
    out = []
    for c in st.crew.values():
        if c.id in busy or not c.alive or not c.awake or c.health < 2 or c.in_duct:
            continue
        o = ws._hunter_order(st, c, alien, sim.ship, weapon_breach_gates=True)
        if o is not None:
            out.append(o)
    return out


def play(seed: int, player: str, kill: int, corrode: float) -> tuple[str, int]:
    K.UPDATED_ALIEN_DAMAGE_TO_KILL = kill
    K.UPDATED_ALIEN_CORRODE_RATE = corrode
    sim = updated_sim(seed)
    policy = squad_orders if player == "squad" else naive_orders
    for tick in range(1, CAP + 1):
        if sim.state.phase is not GamePhase.RUNNING:
            break
        if tick % 2 == 1:                      # a player re-plans ~4x a second
            for o in policy(sim):
                sim.queue_order(o)
        sim.advance()
    ph = sim.state.phase
    return ("won" if ph is GamePhase.WON else "running" if ph is GamePhase.RUNNING
            else "lost"), tick


def _job(args: tuple) -> tuple:
    seed, player, kill, corrode = args
    return args, play(seed, player, kill, corrode)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("seeds", nargs="?", type=int, default=32)
    ap.add_argument("--jobs", type=int, default=16)
    ap.add_argument("--kill", default="6,8,10,14")
    ap.add_argument("--corrode", default="0.1667,0.3333")
    a = ap.parse_args(argv)
    kills = [int(x) for x in a.kill.split(",")]
    corrodes = [float(x) for x in a.corrode.split(",")]
    jobs = [(s, p, k, c) for p in ("naive", "squad") for k in kills for c in corrodes
            for s in range(a.seeds)]
    t0 = time.time()
    with ProcessPoolExecutor(a.jobs) as ex:
        res = list(ex.map(_job, jobs, chunksize=4))
    table: dict = {}
    for (s, p, k, c), (outcome, ticks) in res:
        cell = table.setdefault(f"{p} kill={k} corrode={c:.3f}", {"won": 0, "lost": 0, "running": 0})
        cell[outcome] += 1
    print(f"{len(jobs)} games, {time.time() - t0:.0f} s, {a.seeds} seeds a cell")
    for key, cell in sorted(table.items()):
        n = sum(cell.values())
        print(f"  {key:34s} won {cell['won']:3d}/{n} ({100 * cell['won'] / n:4.0f}%)"
              f"  lost {cell['lost']:3d}  unfinished {cell['running']:3d}")
    out = ROOT / "out" / "tuning"
    out.mkdir(parents=True, exist_ok=True)
    (out / "updated_tuning.json").write_text(json.dumps(table, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
