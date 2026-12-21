"""Replay a trace recorded on the phone against the desktop renderer.

Box P5's gate on real hardware. Record on the phone (debug build)::

    adb shell am start -n com.alienremake.poc/.MainActivity --ei trace 1984 --es profile original
    ... play by touch (or `adb shell input tap/swipe`) ...
    adb exec-out run-as com.alienremake.poc cat files/out/trace.jsonl > trace.jsonl

then ``python tools/android/replay_trace.py trace.jsonl``. The desktop
renderer (real pygame) is given the same clicks, keys and stick positions as
real desktop events on the same passes, with the same clock and seed, and the
`GameState` digest, the panel and the screen are compared after every pass
(`alien_remake.render.trace`). Exit status 0 only if every pass agrees.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from alien_remake.render.pygame_app import PygameRenderer  # noqa: E402
from alien_remake.render.tiles import load  # noqa: E402
from alien_remake.render.trace import read, replay  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    lines = Path(argv[1]).read_text(encoding="utf-8").splitlines()
    header, passes = read(lines)
    renderer = PygameRenderer(
        scale=1, tiles=load(ROOT / "out" / "charset.bin"), intro_wav=None,
        reference_dir=ROOT / "does-not-exist",
    )
    try:
        result = replay(lines, renderer)
    finally:
        renderer.close()
    inputs = {"click": 0, "key": 0}
    for row in passes:
        for ev in row["ev"]:
            if ev[0] in inputs:
                inputs[ev[0]] += 1
    stick = sum(1 for row in passes if row["hat"] != [0, 0])
    print(f"trace: {len(passes)} passes, seed {header['seed']}, "
          f"{inputs['click']} taps, {inputs['key']} keys, "
          f"stick held on {stick} passes")
    print(f"replayed {result.passes} passes ({result.game_passes} with a game "
          f"running) through {' > '.join(result.screens)}")
    if result.ok and result.passes == len(passes):
        print("SAME: state, panel and screen agree after every pass")
        return 0
    for index, what, want, got in result.mismatches:
        print(f"DIFFERENT at pass {index}: {what}: phone {want!r}, desktop {got!r}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
