"""Files written whole, through a temporary file beside them: a crash, a sleep or a full disk leaves the old
content, never half of the new one."""

from __future__ import annotations

import os
import secrets
import stat
from pathlib import Path


def write_whole(path: Path, text: str, *, newline: str | None = None, private: bool = False) -> None:
    """Replace what `path` holds (the file and its folder are made if new). A file keeps the permissions it
    had: it is replaced by another file, which would get the default ones (a script would stop running, a
    private file would open to everyone). A new file gets the usual ones. `private`: only the user reads it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode: int | None = stat.S_IMODE(path.stat().st_mode)
    except FileNotFoundError:
        mode = None
    if private:
        mode = 0o600
    # A name of its own: two writers of one file never share a temporary one.
    tmp = path.with_name(f".{path.name[:100]}.{secrets.token_hex(4)}.tmp")
    # Closed to others until it has the permissions of the file it replaces.
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline=newline) as handle:
            handle.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:  # also a stopped program: nothing is left beside the file
        tmp.unlink(missing_ok=True)
        raise
