"""Opening a project's folder in the system's file manager.

A desktop action the user asks for with a button: the model is not involved and nothing is
read or changed. The command gets the folder as one argument, never through a shell.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from meitapo.errors import Refusal


def open_in_file_manager(folder: Path) -> None:
    """Show `folder` in the file manager, without waiting for it. Raises Refusal when this
    system has no way to do it."""
    if sys.platform == "win32":
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]  # Windows only
        except OSError as exc:
            raise Refusal(f"could not open {folder}: {exc}", "folder.no_viewer", folder=folder) from None
        return
    command = "open" if sys.platform == "darwin" else "xdg-open"
    if shutil.which(command) is None:
        raise Refusal(f"no {command} to open {folder} with", "folder.no_viewer", folder=folder)
    subprocess.Popen(  # a fixed command with the folder as one argument
        [command, str(folder)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
