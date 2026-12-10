"""Run any `tools/diff_<x>.py` differential on all cores.

A diff module provides ``GRIDS = {name: () -> case iterator}`` and
``sweep(cases, orig=None) -> (n, bad)`` (and optionally ``MUTANTS``).
Worker ``k`` of ``W`` regenerates the same case stream and checks the cases
whose index is ``k mod W``, so the pool checks exactly the serial run's cases
with nothing to pickle on the way in; the runner asserts the workers' counts
add up to the full stream. Each worker returns only its count and its
differing cases.

    python tools/diff_pool.py diff_chooser [--grid chooser] [--workers 16]
           [--serial] [--mutant NAME] [--out FILE]

Writes ``out/diff/<module>_<grid>[_<mutant>].json`` (or ``--out``). Exit code
0 when nothing differs, 1 when something does.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from itertools import islice
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"


def _load(module: str) -> Any:
    if str(TOOLS) not in sys.path:
        sys.path.insert(0, str(TOOLS))
    return importlib.import_module(module)


def _worker(module: str, grid: str, k: int, w: int, mutant: str | None) -> tuple[int, int, list[Any]]:
    mod = _load(module)
    if mutant:
        mod.MUTANTS[mutant]()
    cases = islice(mod.GRIDS[grid](), k, None, w)    # index k, k+W, k+2W, ...
    n, bad = mod.sweep(cases)
    return k, n, bad


def run(module: str, grid: str, workers: int, mutant: str | None) -> dict[str, Any]:
    mod = _load(module)
    total = sum(1 for _ in mod.GRIDS[grid]())
    t0 = time.time()
    if workers == 1:
        parts = [_worker(module, grid, 0, 1, mutant)]
    else:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futs = [pool.submit(_worker, module, grid, k, workers, mutant)
                    for k in range(workers)]
            parts = [f.result() for f in futs]
    n = sum(p[1] for p in parts)
    assert n == total, f"workers checked {n} cases, the stream has {total}"
    bad = sorted((b for p in parts for b in p[2]),
                 key=lambda b: json.dumps(b["case"], sort_keys=True))
    return {"module": module, "grid": grid, "mutant": mutant, "workers": workers,
            "cases": n, "differs": len(bad), "seconds": round(time.time() - t0, 1),
            "bad": bad}


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("module")
    ap.add_argument("--grid")
    ap.add_argument("--workers", type=int, default=min(16, os.cpu_count() or 1))
    ap.add_argument("--serial", action="store_true")
    ap.add_argument("--mutant")
    ap.add_argument("--out")
    a = ap.parse_args(argv)
    mod = _load(a.module)
    grids = [a.grid] if a.grid else list(mod.GRIDS)
    worst = 0
    for grid in grids:
        res = run(a.module, grid, 1 if a.serial else a.workers, a.mutant)
        name = f"{a.module}_{grid}" + (f"_{a.mutant}" if a.mutant else "")
        out = Path(a.out) if a.out else ROOT / "out" / "diff" / f"{name}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(res, indent=1))
        causes: dict[str, int] = {}
        for b in res["bad"]:
            c = b.get("cause", "?")
            causes[c] = causes.get(c, 0) + 1
        print(f"{name}: {res['cases']} cases, {res['differs']} differ, "
              f"{res['workers']} worker(s), {res['seconds']} s -> {out}")
        for c, k in sorted(causes.items()):
            print(f"   {k:6d}  {c}")
        worst = max(worst, 1 if res["differs"] else 0)
    return worst


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
