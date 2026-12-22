"""Touch input on the phone feeds the desktop's own input handling.

The checks live in `_touch_checks.py` and run in one subprocess, because they
need `render.pglite` installed as pygame and this process has real pygame.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SCRIPT = HERE / "_touch_checks.py"


def _check_names() -> list[str]:
    tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
    return [
        node.name for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and any(isinstance(d, ast.Name) and d.id == "check"
                for d in node.decorator_list)
    ]


def test_every_touch_check_passes_on_pglite() -> None:
    if not (ROOT / "out" / "charset.bin").exists():
        pytest.skip("needs out/charset.bin (decoded from the user's disk)")
    result = subprocess.run(
        [sys.executable, str(SCRIPT)],
        cwd=ROOT, capture_output=True, text=True, timeout=600,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    names = _check_names()
    assert names, "no checks found"
    for name in names:
        assert f"ok {name}" in result.stdout, result.stdout
