"""Folders the user has shared with the model, and the rules for paths in them.

The model only ever names paths; this module decides what they mean. A path
must resolve — after following every symlink — to somewhere inside a shared
folder, and writing needs a folder shared for writing. Version-control
internals are never written.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Literal

from pydantic import BaseModel, ConfigDict

Access = Literal["read", "write"]
PROTECTED_PARTS = {".git", ".hg", ".svn"}


class Workspace(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str  # absolute, as the user picked it
    access: Access = "read"

    @property
    def root(self) -> Path:
        return Path(self.path).resolve()


class PathError(ValueError):
    """The model asked for a path it may not use (shown to the model as the tool result)."""


def names(workspaces: tuple[Workspace, ...]) -> dict[str, Workspace]:
    """Short names the model uses: the folder name, made unique with a suffix."""
    result: dict[str, Workspace] = {}
    for ws in workspaces:
        base = Path(ws.path).name or "root"
        name, n = base, 2
        while name in result:
            name, n = f"{base}-{n}", n + 1
        result[name] = ws
    return result


def resolve(workspaces: tuple[Workspace, ...], path: str, *, write: bool = False) -> tuple[Workspace, Path]:
    """Map a model-given path to a real path inside a shared folder.

    Accepted forms: "<folder name>/<relative path>", a path relative to the
    only shared folder, or an absolute path inside a shared folder.
    """
    if not workspaces:
        raise PathError("no folders are shared with you")
    named = names(workspaces)
    raw = path.strip().replace("\\", "/") or "."
    candidate: Path | None = None
    workspace: Workspace | None = None
    if raw.startswith("/") or raw.startswith("~"):
        target = Path(raw).expanduser().resolve()
        for ws in workspaces:
            if target == ws.root or target.is_relative_to(ws.root):
                workspace, candidate = ws, target
                break
    else:
        first, _, rest = raw.partition("/")
        if first in named:
            workspace, relative = named[first], rest or "."
        elif len(workspaces) == 1:
            workspace, relative = workspaces[0], raw
        else:
            raise PathError(f"start the path with a shared folder name: {', '.join(named)}")
        candidate = (workspace.root / relative).resolve()
        if not (candidate == workspace.root or candidate.is_relative_to(workspace.root)):
            candidate = None
    if candidate is None or workspace is None:
        raise PathError(f"{path!r} is outside the shared folders")
    if write:
        if workspace.access != "write":
            raise PathError(f"{display(workspaces, candidate)} is in a read-only folder")
        if PROTECTED_PARTS & set(candidate.relative_to(workspace.root).parts):
            raise PathError("version-control internals cannot be changed")
    return workspace, candidate


def display(workspaces: tuple[Workspace, ...], path: Path) -> str:
    """How a real path is shown to the model and the user: <folder name>/<relative>."""
    for name, ws in names(workspaces).items():
        if path == ws.root or path.is_relative_to(ws.root):
            relative = path.relative_to(ws.root)
            return str(PurePosixPath(name, *relative.parts))
    return str(path)
