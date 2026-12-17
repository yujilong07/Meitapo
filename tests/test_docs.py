"""The documents that are written by a tool are in step with what they are written from."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_the_decisions_index_lists_every_entry():
    """A new entry in docs/decisions.md needs `tools/decisions_index.py` run, or the index (what a reader finds a decision by) lies."""
    done = subprocess.run([sys.executable, str(ROOT / "tools" / "decisions_index.py"), "--check"], check=False)
    assert done.returncode == 0, "run: .venv/bin/python tools/decisions_index.py"
