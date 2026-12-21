"""Box P5's gate, on the desktop: a session played by touches on
`render.pglite` (as the phone plays it) and the same inputs given to the
desktop renderer as real pygame events leave the same `GameState`, the same
panel and the same screen after every pass, in both presets.

`_trace_record.py` records the session in a subprocess (pglite cannot share a
process with real pygame); `render.trace.replay` replays it here. A trace
recorded on the phone itself is replayed the same way by
``tools/android/replay_trace.py``.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from alien_remake.render.pygame_app import PygameRenderer
from alien_remake.render.tiles import load
from alien_remake.render.trace import replay

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
CHARSET = ROOT / "out" / "charset.bin"
PLAY_PASSES = 900

pytestmark = pytest.mark.skipif(
    not CHARSET.exists(),
    reason="needs out/charset.bin (decoded from the user's disk)",
)


def _record(tmp_path: Path, profile: str) -> list[str]:
    out = tmp_path / f"{profile}.jsonl"
    result = subprocess.run(
        [sys.executable, str(HERE / "_trace_record.py"), str(out), profile,
         str(PLAY_PASSES)],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return out.read_text(encoding="utf-8").splitlines()


def _replay(lines: list[str]):  # type: ignore[no-untyped-def]
    renderer = PygameRenderer(scale=1, tiles=load(CHARSET), intro_wav=None,
                              reference_dir=ROOT / "does-not-exist")
    try:
        return replay(lines, renderer)
    finally:
        renderer.close()


@pytest.mark.parametrize("profile", ["original", "updated"])
def test_touches_and_desktop_events_leave_the_same_state(
    tmp_path: Path, profile: str,
) -> None:
    lines = _record(tmp_path, profile)
    result = _replay(lines)
    assert result.mismatches == []
    assert result.passes == len(lines) - 1
    assert "PLAYING" in result.screens
    assert result.game_passes >= PLAYING_FLOOR

    # The comparison can fail: without the FIREs the game goes another way,
    # and the replay says so on the pass of the first order.
    rows = [json.loads(line) for line in lines]
    for row in rows[1:]:
        if row["screen"] == "PLAYING":
            row["ev"] = [e for e in row["ev"] if e[:2] != ["key", "SPACE"]]
    broken = _replay([json.dumps(row) for row in rows])
    assert broken.mismatches and broken.mismatches[0][1] in ("state", "panel")


#: Passes with a game running that a replay must have compared.
PLAYING_FLOOR = PLAY_PASSES
