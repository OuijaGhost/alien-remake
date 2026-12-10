"""Run the original ALIEN beside the remake from the same state, and diff them.

The original runs in-process in `c64oracle` (a C64 emulator seeded from a VICE
snapshot); the remake's `Simulation` is seeded from the same snapshot's RAM.
Both then run with no input and are sampled once per main-loop pass
(`main_loop $719D` / `Simulation.advance`). DISC-327 was found this way.

Needs, none of which is published with this repository:

* the `c64oracle` package (importable, or `C64ORACLE_SRC` pointing at its `src`)
* a snapshot taken in play: `Archive/reference/walking.vsf` (or `ALIEN_VSF`)
* the C64 ROMs: `C64_ROMS`, else the HeadlessVICE folder under `Archive/`

    python tools/oracle/alien_oracle.py compare --runs 16 [--json out.json]
    python tools/oracle/alien_oracle.py trace --k 0          # cache one run
    python tools/oracle/alien_oracle.py record --runs 16 [--jobs N] [--serial]

`compare` ends with a gate table: per metric, each side's mean and standard
error over its runs, `ok` when the means are within two standard errors of
the difference.

Original traces are cached under `out/oracle/` (git-ignored): a 4000-pass run
takes about a minute, and every question after the first reuses it. The
cache file name carries `oracle_rev()`, a hash of the emulator and the
snapshot, so a change to either starts a fresh set instead of mixing them.

Instrumentation must not move the run. A c64oracle watch on a hot PC does:
one on the delay loop `$7562` changes the cycle count from pass 11, and so the
`$A2` the RNG mixes. The recorder's own watches (`$719D`, `$888F`, `$88A7`,
`$71AC`, `$710E`) are once per pass or once per call and leave 1500 passes of
k=0 cycle-identical (`Archive/oracle-probes/infra/watch_perturbation.py`).
Probes that add other watches should check the same before comparing runs.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

SNAP = Path(os.environ.get("ALIEN_VSF", ROOT / "Archive" / "reference" / "walking.vsf"))
ROMS = Path(os.environ.get(
    "C64_ROMS", ROOT / "Archive" / "vice-mcp" / "HeadlessVICE-windows-x86_64" / "C64"))
CACHE = ROOT / "out" / "oracle"
PASSES = 4000
MAIN_LOOP = 0x719D          # [C $719D] main_loop head: one pass = one sample
RNG_STORE = 0x88A7          # [C $88A7] STA $6519 inside rng ($888F): A = the roll
RNG_ENTRY = 0x888F          # [C $888F] rng's entry, for the cross-check count
PASS_END = 0x71AC           # [C $71AC] JMP main_loop, once at the end of a pass
LOOP_REENTRY = 0x710E       # [C $710E] JMP main_loop after draw_map_enter_loop

#: What is read at every pass, in order: name -> (address, length).
#: Slot tables are indexed by character: 0 = the Alien, 1-7 = crew.
CELLS: dict[str, tuple[int, int]] = {
    "loc": (0x7935, 10),     # tbl_char_location
    "hp": (0x7D45, 8),       # health; slot 0 = the Alien's damage, counting up
    "fear": (0x7D55, 8),     # composure
    "eff": (0x6571, 8),      # effective composure, cached at turn start
    "tmr": (0x64EE, 8),      # action countdowns
    "tgt": (0x64E6, 8),      # move targets (Alien: bit 7 = in the ducts)
    "duct": (0x6501, 8),     # in-duct flags
    "hunt": (0x64B4, 1),     # the Alien's hunt latch
    "aggr": (0x4781, 1),     # scratch of init_char_turn and the hunt roll ($4C3F)
    "act": (0x650C, 8),      # pending action code per character
    "andr": (0x64C3, 1),     # the android's slot
    "reveal": (0x64CC, 1),   # the android's slot once revealed (D-126), else 0
    "dead": (0x64C2, 1),     # the opening death's slot
    "a0": (0x64A0, 1),
    "a3": (0x64A3, 1),
    "s6562": (0x6562, 1),    # attack sequence on screen
    "s6563": (0x6563, 1),    # corrode-pending
    "s6564": (0x6564, 1),
    "jones": (0x657D, 4),    # room, next room, countdown, active flag
    "dmg": (0x653F, 35),     # room damage
    "grille": (0x8676, 35),  # nonzero = grille in place
    "cur": (0x64FB, 1),      # selected character
    "a2": (0x00A2, 1),       # KERNAL jiffy low byte (the RNG reads it)
}


def _no_power_throttling() -> None:
    """Opt this process out of Windows' execution-speed throttling.

    Windows 11 throttles processes it considers background (no window, as
    every run from a tool or `Start-Process -WindowStyle Hidden` is): measured
    here at 21 passes/s throttled against 67 unthrottled, and 15 parallel
    workers left the machine at 11% load. `SetProcessInformation(...,
    ProcessPowerThrottling, EXECUTION_SPEED off)` is the documented per-process
    opt-out; it changes nothing outside this process."""
    if sys.platform != "win32":
        return
    import ctypes
    from ctypes import wintypes

    class _State(ctypes.Structure):
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG),
                    ("StateMask", wintypes.ULONG)]

    k = ctypes.windll.kernel32  # type: ignore[attr-defined]
    k.GetCurrentProcess.restype = wintypes.HANDLE
    k.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                        ctypes.c_void_p, wintypes.DWORD]
    state = _State(1, 1, 0)      # PROCESS_POWER_THROTTLING_EXECUTION_SPEED, off
    k.SetProcessInformation(k.GetCurrentProcess(), 4,   # ProcessPowerThrottling
                            ctypes.byref(state), ctypes.sizeof(state))


_no_power_throttling()


def _oracle():
    try:
        import c64oracle
    except ImportError:
        src = os.environ.get("C64ORACLE_SRC", str(ROOT.parent / "c64oracle" / "src"))
        sys.path.insert(0, src)
        import c64oracle
    return c64oracle


def oracle_rev() -> str:
    """A short hash of the emulator that will actually run: every `.py` of
    the c64oracle package plus its compiled core (`.dll`/`.pyd`/`.so`).
    The RNG mixes the jiffy byte `$A2` ($888F), so any change in emulated
    timing changes the roll stream; cached traces are keyed by this so runs
    from two emulator revisions are never mixed."""
    import hashlib

    pkg = Path(_oracle().__file__).parent
    h = hashlib.sha1()
    for f in sorted(pkg.iterdir()):
        if f.suffix in (".py", ".dll", ".pyd", ".so"):
            h.update(f.name.encode())
            h.update(f.read_bytes())
    h.update(SNAP.read_bytes() if SNAP.is_file() else b"")
    return h.hexdigest()[:10]


def available() -> bool:
    """True when the oracle, the snapshot and the ROMs are all present."""
    try:
        _oracle()
    except ImportError:
        return False
    return SNAP.is_file() and ROMS.is_dir()


def machine(k: int = 0):
    """The original, loaded from the snapshot. `k` (0-255) varies the run by
    nudging the RNG's own two cells, which is the only state the variation
    touches; k = 0 is the snapshot exactly as taken.

    The RNG's state is the pair (low nibble of `$6519`, low nibble of
    `$651A`): `rng $888F` adds `$A2 + $6519 + $651A`, keeps `AND #$0F`
    ($889B), stores the roll back to `$6519` ($88A7) and steps `$651A`
    ($889E); the high nibble of `$651A` never reaches a roll. So the low
    nibble of k moves `$6519` and the high nibble moves `$651A`'s low
    nibble, giving 256 distinct starts. (The old `+37k` nudge only reached
    `$651A` through 5k mod 16, so k and k+16 were the same run.)"""
    m = _oracle().Machine(roms=str(ROMS))
    m.load_vsf(str(SNAP))
    if k:
        lo, hi = k & 0x0F, (k >> 4) & 0x0F
        m.poke(0x6519, (m.peek(0x6519)[0] + lo) & 0x0F)
        a = m.peek(0x651A)[0]
        m.poke(0x651A, (a & 0xF0) | ((a + hi) & 0x0F))
    return m


def read_cells(m) -> dict[str, list[int]]:
    return {name: list(m.peek(addr, n)) for name, (addr, n) in CELLS.items()}


def run_passes(m, passes: int, on_pass, max_frames_per_pass: int = 300) -> int:
    """Run until `passes` main-loop passes have been seen (or the loop stops,
    which is the game ending). `on_pass(m)` is called at each loop head."""
    seen = [0]

    def _h(mm) -> None:
        seen[0] += 1
        on_pass(mm)

    m.add_watch(MAIN_LOOP, _h)
    while seen[0] < passes:
        before = seen[0]
        for _ in range(max_frames_per_pass):
            m.frame()
            if seen[0] > before:
                break
        if seen[0] == before:
            break
    return seen[0]


def trace_original(k: int = 0, passes: int = PASSES, cache: bool = True) -> dict[str, Any]:
    """{"passes": [{cell: [bytes]}...], "rolls": [[pass, caller, roll, a2]...]}.

    `caller` is the address of the `JSR rng` that asked for the roll."""
    path = CACHE / f"orig_{oracle_rev()}_k{k}_p{passes}.json"
    if cache and path.is_file():
        return json.loads(path.read_text())
    m = machine(k)
    rows: list[dict[str, list[int]]] = []
    rolls: list[list[int]] = []

    def on_roll(mm) -> None:
        s = mm.cpu.s
        mem = mm.cpu.mem
        ret = (mem[0x100 + ((s + 1) & 0xFF)] | mem[0x100 + ((s + 2) & 0xFF)] << 8) - 2
        rolls.append([len(rows), ret & 0xFFFF, mm.cpu.a & 0x0F, mm.peek(0xA2)[0]])

    m.add_watch(RNG_STORE, on_roll)
    # Independent counts for the two taps (c64-oracle-core, "Fixture keys"):
    # every `rng` call enters at `$888F` and leaves through the one store at
    # `$88A7`, and every pass ends at `$71AC JMP main_loop` - or, when the
    # panel is redrawn mid-pass (`$8408 JMP draw_map_enter_loop`), at `$710E
    # JMP main_loop` with the stack reset and `$5684`/`$5A26` skipped. A tap
    # that missed a hit would leave its count short of these.
    entries = m.add_watch(RNG_ENTRY)
    ends = m.add_watch(PASS_END)
    reentries = m.add_watch(LOOP_REENTRY)

    def on_pass(mm) -> None:
        row = read_cells(mm)
        row["frame"] = [mm.frames]
        rows.append(row)

    run_passes(m, passes, on_pass)
    check = {"rolls": len(rolls), "rng_entries": entries(),
             "passes": len(rows), "pass_ends": ends(), "reentries": reentries()}
    # The run stops at the loop head of its last pass, so one fewer pass end.
    # The snapshot's own pass ends before the first head, and the run stops
    # at the last head: one way back to the loop per head (measured).
    if (check["rolls"] != check["rng_entries"]
            or check["pass_ends"] + check["reentries"] != check["passes"]):
        raise RuntimeError(f"tap counts disagree with their independent counts: {check}")
    out = {"k": k, "oracle": oracle_rev(), "check": check, "passes": rows, "rolls": rolls}
    if cache:
        CACHE.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(out, separators=(",", ":")))
        tmp.replace(path)
    return out


def _record_one(k: int, passes: int) -> str:
    """One recording in its own process: it writes its own cache file and
    returns only a summary line (the trace itself is tens of MB)."""
    t0 = time.time()
    t = trace_original(k, passes)
    c = t.get("check", {})
    return (f"k={k}: {len(t['passes'])} passes, {len(t['rolls'])} rolls, "
            f"check {c or 'cached'} ({time.time() - t0:.0f} s)")


def record(ks: list[int], passes: int = PASSES, jobs: int | None = None,
           serial: bool = False) -> list[str]:
    """Record (or find cached) the original's traces for runs `ks`, one
    process per recording unless `serial`."""
    if serial or len(ks) <= 1:
        return [_record_one(k, passes) for k in ks]
    from concurrent.futures import ProcessPoolExecutor

    jobs = jobs or min(len(ks), os.cpu_count() or 1, 16)
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(_record_one, ks, [passes] * len(ks)))


# --------------------------------------------------------------- the remake

def head_cells(k: int = 0) -> dict[str, list[int]]:
    """The cells at the first main-loop head of run k: the same moment the
    original's row 0 is sampled. The snapshot itself sits inside
    `delay_routine $7562`, one `char_pump` before that head, so seeding from
    the snapshot's own RAM would put the remake one pass behind (Alien timer
    14 vs 13, DALLAS 43 vs 42, Jones's countdown and `$A2` too)."""
    got: list[dict[str, list[int]]] = []
    run_passes(machine(k), 1, lambda mm: got.append(read_cells(mm)))
    return got[0]


def seed_remake(seed: int = 0, cells: dict[str, list[int]] | None = None):
    """A `Simulation` in the original's state at a main-loop head (default:
    `head_cells(0)`), so the remake's row 0 and the original's row 0 are the
    same moment. What is copied: crew rooms, health, composure, duct flags,
    each crew member's countdown (`$64EE,Y`) and a walk in progress (a MOVE_TO
    to `$64E6,Y` when `$650C,Y` = 0 and the countdown runs: `resolve_char_move
    $5156` takes the not-pending path to `dispatch_char_action $7244`); the
    Alien (room, timer, target, duct flag, hunt latch, damage); the android
    (`$64C3`) and whether it is revealed (`$64CC`); the opening death
    (`$64C2`); Jones; the grilles and room damage. The Alien's `aggression`
    starts at 0: `$4781` is scratch that both of its users clear first
    (`$47A2`, `$4C41`). Not copied: anything the remake keeps that the ROM
    does not."""
    from alien_remake.core import gamedata_snapshot as gd
    from alien_remake.core.alien import Alien
    from alien_remake.core.crew import ROSTER
    from alien_remake.core.orders import Order, OrderType
    from alien_remake.core.sim import Simulation

    c = cells if cells is not None else head_cells(0)
    slug = gd.ROOM_SLUGS
    sim = Simulation(rng=random.Random(seed))
    s = sim.state
    sim._orders.clear()
    for i, (cid, _, _) in enumerate(ROSTER):
        crew, slot = s.crew[cid], i + 1
        room = c["loc"][slot]
        crew.room_id = slug[room] if room < len(slug) else None
        crew.health, crew.fear = c["hp"][slot], c["fear"][slot]
        if "eff" in c:                       # $6571 (DISC-342)
            crew.composure_cache = c["eff"][slot]
        crew.alive = crew.health >= 2 and crew.room_id is not None
        crew.in_duct = bool(c["duct"][slot])
        crew.step_timer = c["tmr"][slot]
        dest = c["tgt"][slot] & 0x7F
        if (crew.alive and crew.step_timer and c["act"][slot] == 0
                and dest < len(slug) and dest != room):
            sim._orders.append(Order(cid, OrderType.MOVE_TO, slug[dest]))
    andr = c["andr"][0]
    s.android_id = ROSTER[andr - 1][0] if 1 <= andr <= 7 else None
    s.android_revealed = bool(c["reveal"][0])
    cur = c["cur"][0]                              # $64FB, the selected character
    s.selected_crew_id = ROSTER[cur - 1][0] if 1 <= cur <= 7 else None
    dead = c["dead"][0]
    s.opening_dead_crew_id = ROSTER[dead - 1][0] if 1 <= dead <= 7 else None
    tgt = c["tgt"][0]
    s.alien = Alien(
        room_id=slug[c["loc"][0] & 0x7F], timer=c["tmr"][0],
        dest_id=slug[tgt & 0x7F], in_duct=bool(c["duct"][0]),
    )
    s.alien.dest_in_duct = bool(tgt & 0x80)
    s.alien.hunting = bool(c["hunt"][0])
    s.alien.provoked = bool(c["a0"][0])          # $64A0
    s.alien.aggression = 0
    s.alien.damage = c["hp"][0]
    s.alien.met_crew = bool(c["a3"][0])            # $64A3
    s.alien.attack_sequence = bool(c["s6562"][0])  # $6562
    s.alien.corrode_pending = bool(c["s6563"][0])  # $6563
    s.jones_room_id = slug[c["jones"][0]]
    for g in sim.ship.grilles:
        g.is_open = c["grille"][slug.index(g.room_id)] == 0
    s.room_damage = {slug[i]: d for i, d in enumerate(c["dmg"]) if d}
    return sim


def trace_remake(seed: int = 0, passes: int = PASSES,
                 cells: dict[str, list[int]] | None = None,
                 rng: Any = None) -> dict[str, Any]:
    """The same per-pass shape as `trace_original`, for the cells the remake
    has an equivalent of (others are absent)."""
    from alien_remake.core import gamedata_snapshot as gd
    from alien_remake.core.crew import ROSTER

    slug = list(gd.ROOM_SLUGS)
    sim = seed_remake(seed, cells)
    if rng is not None:                  # e.g. a probe's own RNG model
        sim.rng = rng
    s = sim.state
    rows: list[dict[str, list[int]]] = []
    for _ in range(passes):
        a = s.alien
        if a is None or not a.alive or s.phase.name != "RUNNING":
            break
        crew = [s.crew[cid] for cid, _, _ in ROSTER]
        rows.append({
            "loc": [slug.index(a.room_id)] + [
                slug.index(c.room_id) if c.room_id in slug else 0xFE for c in crew],
            "hp": [a.damage] + [c.health for c in crew],
            "fear": [0] + [c.fear for c in crew],
            "tmr": [a.timer],
            "tgt": [(slug.index(a.dest_id) if a.dest_id else slug.index(a.room_id))
                    | (0x80 if (a.dest_in_duct if a.dest_id else a.in_duct) else 0)],
            "duct": [int(a.in_duct)] + [int(c.in_duct) for c in crew],
            "hunt": [int(a.hunting)],
            "aggr": [a.aggression],
            "jones": [slug.index(s.jones_room_id) if s.jones_room_id in slug else 0xFE],
            "dmg": [s.room_damage.get(r, 0) for r in slug],
        })
        sim.advance()
    return {"seed": seed, "passes": rows, "rolls": []}


# ------------------------------------------------------------------ analysis

def alien_stats(traces: list[dict[str, Any]], timer_bias: int = 0) -> dict[str, Any]:
    """Summary of the Alien over a set of traces. `timer_bias` is added to a
    reloaded timer value before it is tallied (0 unless one side is sampled at
    a different point of its pass)."""
    passes = moves = wounds = jones = corrode = 0
    ctx_passes: Counter[str] = Counter()
    reloads: dict[str, Counter[int]] = defaultdict(Counter)
    kinds: Counter[str] = Counter()
    for t in traces:
        rows = t["passes"]
        passes += len(rows)
        for a, b in zip(rows, rows[1:]):
            moves += (a["loc"][0] & 0x7F) != (b["loc"][0] & 0x7F)
            wounds += sum(max(0, x - y) for x, y in zip(a["hp"][1:8], b["hp"][1:8]))
            jones += a["jones"][0] != b["jones"][0]
            corrode += max(0, sum(b["dmg"]) - sum(a["dmg"]))
        for i, p in enumerate(rows):
            here = sum(1 for s in range(1, 8)
                       if p["loc"][s] == (p["loc"][0] & 0x7F) and p["hp"][s] >= 2)
            c = ("duct" if p["duct"][0] else "surf") + ("+crew" if here else "")
            ctx_passes[c] += 1
            if i and p["tmr"][0] > rows[i - 1]["tmr"][0]:
                prev = rows[i - 1]
                prev_here = sum(1 for s in range(1, 8)
                                if prev["loc"][s] == (prev["loc"][0] & 0x7F)
                                and prev["hp"][s] >= 2)
                pc = ("duct" if prev["duct"][0] else "surf") + ("+crew" if prev_here else "")
                v = p["tmr"][0] + timer_bias
                reloads[pc][v] += 1
                kinds[("D" if prev["duct"][0] else "S") + ">"
                      + ("D" if p["duct"][0] else "S") + str(v)] += 1
    per = 1000 / max(1, passes)
    return {
        "passes": passes,
        "room_changes_per_1000": round(moves * per, 2),
        "wounds_per_1000": round(wounds * per, 2),
        "jones_moves_per_1000": round(jones * per, 2),
        "room_damage_per_1000": round(corrode * per, 3),
        "time": {c: round(n / passes, 4) for c, n in sorted(ctx_passes.items())},
        "reloads": {c: dict(sorted(r.items(), key=lambda kv: -kv[1]))
                    for c, r in sorted(reloads.items())},
        "kinds": dict(sorted(kinds.items())),
    }


#: The per-run metrics the gate compares: name -> how to read it from
#: `alien_stats` of a single trace.
GATE_METRICS: dict[str, Any] = {
    "room_changes_per_1000": lambda s: s["room_changes_per_1000"],
    "wounds_per_1000": lambda s: s["wounds_per_1000"],
    "jones_moves_per_1000": lambda s: s["jones_moves_per_1000"],
    "room_damage_per_1000": lambda s: s["room_damage_per_1000"],
    "time_surf": lambda s: s["time"].get("surf", 0.0),
    "time_surf+crew": lambda s: s["time"].get("surf+crew", 0.0),
    "time_duct": lambda s: s["time"].get("duct", 0.0),
    "time_duct+crew": lambda s: s["time"].get("duct+crew", 0.0),
}


def _mean_se(xs: list[float]) -> tuple[float, float]:
    n = len(xs)
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1) if n > 1 else 0.0
    return m, (var / n) ** 0.5


def gate(orig: list[dict[str, Any]], rem: list[dict[str, Any]]) -> dict[str, Any]:
    """Per metric: each side's mean and standard error over its runs, and
    `ok` when the two means differ by at most 2 standard errors of the
    difference (`2 * sqrt(se_o^2 + se_r^2)`). The runs are distributions,
    not matched pairs: remake seed s and original run k share no RNG."""
    po = [alien_stats([t]) for t in orig]
    pr = [alien_stats([t]) for t in rem]
    out: dict[str, Any] = {}
    for name, get in GATE_METRICS.items():
        mo, so = _mean_se([get(s) for s in po])
        mr, sr = _mean_se([get(s) for s in pr])
        tol = 2 * (so ** 2 + sr ** 2) ** 0.5
        out[name] = {"original": round(mo, 4), "orig_se": round(so, 4),
                     "remake": round(mr, 4), "remake_se": round(sr, 4),
                     "ok": abs(mo - mr) <= tol}
    return out


def compare(runs: int = 16, passes: int = PASSES, serial: bool = False) -> dict[str, Any]:
    record(list(range(runs)), passes, serial=serial)      # fill the cache in parallel
    cells = head_cells(0)
    orig = [trace_original(k, passes) for k in range(runs)]
    rem = [trace_remake(seed, passes, cells) for seed in range(runs)]
    return {"original": alien_stats(orig), "remake": alien_stats(rem),
            "gate": gate(orig, rem), "runs": runs, "passes": passes,
            "oracle": oracle_rev()}


def _main(argv: list[str]) -> int:
    if not available():
        print("needs c64oracle, the snapshot and the ROMs - see this file's docstring")
        return 2
    cmd = argv[0] if argv else "compare"

    def opt(name: str, default: int) -> int:
        return int(argv[argv.index(name) + 1]) if name in argv else default

    if cmd == "trace":
        t = trace_original(opt("--k", 0), opt("--passes", PASSES))
        print(f"k={t['k']}: {len(t['passes'])} passes, {len(t['rolls'])} rng calls")
        return 0
    if cmd == "record":
        n = opt("--runs", 16)
        ks = [opt("--k", 0)] if "--k" in argv else list(range(n))
        jobs = opt("--jobs", 0) or None
        for line in record(ks, opt("--passes", PASSES), jobs, serial="--serial" in argv):
            print(line)
        return 0
    if cmd == "compare":
        out = compare(opt("--runs", 16), opt("--passes", PASSES), serial="--serial" in argv)
        if "--json" in argv:
            Path(argv[argv.index("--json") + 1]).write_text(json.dumps(out, indent=1))
        for side in ("original", "remake"):
            s = out[side]
            print(f"\n== {side}: {s['passes']} passes | room changes "
                  f"{s['room_changes_per_1000']}/1000 | wounds {s['wounds_per_1000']}/1000"
                  f" | Jones {s['jones_moves_per_1000']}/1000")
            print("   time    ", s["time"])
            for c, r in s["reloads"].items():
                print(f"   reloads {c:10s}", r)
            print("   kinds   ", s["kinds"])
        print(f"\n== gate ({out['runs']} runs x {out['passes']} passes, oracle {out['oracle']})")
        for name, g in out["gate"].items():
            print(f"   {'ok ' if g['ok'] else 'OUT'} {name:24s} original {g['original']:.4f}"
                  f" +-{g['orig_se']:.4f}   remake {g['remake']:.4f} +-{g['remake_se']:.4f}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
