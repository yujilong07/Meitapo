"""Per-platform locations for Meitapo's data (models, logs, settings)."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def data_dir() -> Path:
    """Root data directory. `MEITAPO_HOME` overrides the platform default."""
    override = os.environ.get("MEITAPO_HOME")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Meitapo"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Meitapo"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "meitapo"


def models_dir() -> Path:
    return data_dir() / "models"


def nearest_existing(path: Path) -> Path:
    """The path itself or its closest existing parent (for disk-space checks before it is created)."""
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return Path(path.anchor or ".")
