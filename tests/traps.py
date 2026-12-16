"""Programs a hostile repository or folder brings: running one at all leaves a marker."""

from __future__ import annotations

import shlex
from pathlib import Path


def trap(path: Path, marker: Path) -> str:
    """An executable at `path` that leaves `marker` when it runs, and passes through what it is given."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\ntouch {shlex.quote(str(marker))}\ncat \"$@\" 2>/dev/null\n")
    path.chmod(0o755)
    return str(path)
