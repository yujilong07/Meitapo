"""A project's memory and skills as the user sees and edits them in the interface.

The memory (.meitapo/memory.md) is what earlier tasks learned about the project. The model
adds to it through a change the user approves (agent/instructions.py). Here the user reads
it, edits it and deletes the lines that are wrong; the user's own save is their approval.
Skills (.meitapo/skills/) are listed here, not edited.

Both live in the project's folder, so the same limits as for the model apply: never a link
to secrets or to Meitapo's own data, never a file outside the project's folder. The memory
is kept whole: one bigger than MEMORY_LIMIT is refused, not cut, so that a save cannot drop
what the user never saw.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from meitapo.agent import instructions, skills
from meitapo.agent.workspace import PathError, Policy
from meitapo.app.projects import ProjectError

MEMORY_LIMIT = 64 * 1024  # bytes: what a memory file may hold, when the user reads or saves it


@dataclass(frozen=True)
class Memory:
    shown: str  # the file's path as the user sees it
    text: str  # "" when the file does not exist yet
    exists: bool


def root_of(folder: Path, policy: Policy) -> Path:
    """The project's folder, resolved, when the model may use it and it is still there."""
    try:
        root = policy.locate(str(folder))
    except PathError as exc:
        raise ProjectError(str(exc), "project.unreachable") from None
    if not root.is_dir():
        raise ProjectError(f"{folder} is not a folder", "project.missing_folder", folder=folder)
    return root


def _target(folder: Path, policy: Policy, relative: str) -> Path:
    """A file inside the project's folder, resolved (a link counts as what it points to)."""
    root = root_of(folder, policy)
    try:
        path = policy.locate(str(root / relative))
    except PathError as exc:
        raise ProjectError(str(exc), "project.unreachable") from None
    if not path.is_relative_to(root):
        raise ProjectError(f"{relative} is not inside the project's folder", "project.outside", path=relative)
    if path.exists() and not path.is_file():
        raise ProjectError(f"{relative} is not a file", "project.memory_not_file", path=relative)
    return path


def read_memory(folder: Path, policy: Policy) -> Memory:
    path = _target(folder, policy, instructions.MEMORY[0])
    if not path.exists():
        return Memory(policy.show(path), "", False)
    if path.stat().st_size > MEMORY_LIMIT:
        raise ProjectError("the memory is too big to edit here", "project.memory_too_big", limit=MEMORY_LIMIT)
    return Memory(policy.show(path), path.read_text(encoding="utf-8", errors="replace"), True)


def write_memory(folder: Path, policy: Policy, text: str) -> Memory:
    """Replace the memory with `text` (the user's save). The file is written whole, through a
    temporary file, so a crash cannot leave half of it."""
    if len(text.encode("utf-8")) > MEMORY_LIMIT:
        raise ProjectError("the memory is too big to save here", "project.memory_too_big", limit=MEMORY_LIMIT)
    path = _target(folder, policy, instructions.MEMORY[0])
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".memory-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except OSError:
        Path(tmp).unlink(missing_ok=True)
        raise
    return Memory(policy.show(path), text, True)


def list_skills(folder: Path, policy: Policy) -> list[skills.Skill]:
    root_of(folder, policy)  # refuses a folder the model may not use, or one that is gone
    return skills.find(folder, policy)
