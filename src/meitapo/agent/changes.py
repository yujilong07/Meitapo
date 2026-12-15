"""File changes the model proposes: a diff to approve, then apply, and undo.

Every change keeps the file's text before and after, so it can be undone.
Applying and undoing first check the file still holds the text we expect, so
neither ever overwrites an edit someone made in the meantime.
"""

from __future__ import annotations

import difflib
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel, Field

from meitapo.errors import Refusal
from meitapo.paths import data_dir

Status = Literal["pending", "applied", "rejected", "undone"]
T = TypeVar("T")


class ChangeError(Refusal):
    pass


class Change(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    chat_id: str
    path: str  # absolute
    shown_path: str  # as the model and the user see it: <folder>/<relative>
    before: str | None  # None: the file does not exist yet
    after: str
    status: Status = "pending"
    created: float = Field(default_factory=time.time)

    @property
    def diff(self) -> str:
        return unified_diff(self.shown_path, self.before, self.after)

    def summary(self) -> dict:
        added = removed = 0
        for line in self.diff.splitlines():
            if line.startswith("+") and not line.startswith("+++"):
                added += 1
            elif line.startswith("-") and not line.startswith("---"):
                removed += 1
        return {"added": added, "removed": removed, "new_file": self.before is None}


def unified_diff(name: str, before: str | None, after: str) -> str:
    lines = difflib.unified_diff(
        (before or "").splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile="/dev/null" if before is None else f"a/{name}",
        tofile=f"b/{name}",
        n=3,
    )
    return "".join(line if line.endswith("\n") else line + "\n" for line in lines)


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _write(path: Path, text: str) -> None:
    """Write `text` (lines end in "\n", as _read gives them) with the line endings the
    file has: a Windows file stays CRLF and a Unix file LF on every system. Otherwise one
    edit turned every line of a CRLF file into a change, and on Windows every line of an
    LF one. A new file gets "\n"."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.meitapo-tmp")
    tmp.write_text(text, encoding="utf-8", newline=_newline(path))
    tmp.replace(path)


def _newline(path: Path) -> str:
    """The line ending most of the file's lines have. A file with mixed endings is written
    all in that one: the diff the user approved shows the lines that changed, but the
    other lines' endings change too, and undo writes them in that ending as well."""
    try:
        raw = path.read_bytes()
    except OSError:
        return "\n"
    crlf = raw.count(b"\r\n")
    return "\r\n" if crlf and crlf * 2 >= raw.count(b"\n") else "\n"


def _io(change: Change, action: Callable[..., T], *args: object) -> T:
    """A read or write of the change's file; failing (read-only, disk full, no longer
    UTF-8 text), a ChangeError that says so, never an error the caller does not expect."""
    try:
        return action(*args)
    except (OSError, ValueError) as exc:  # UnicodeDecodeError is a ValueError
        reason = getattr(exc, "strerror", None) or ("not UTF-8 text" if isinstance(exc, UnicodeError) else str(exc))
        raise ChangeError(
            f"{change.shown_path} could not be read or written: {reason}", "change.io_failed",
            path=change.shown_path, reason=reason,
        ) from exc  # fmt: skip


class ChangeLog:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or data_dir() / "changes"

    def _file(self, change_id: str) -> Path:
        return self.root / f"{change_id}.json"

    def save(self, change: Change) -> Change:
        self.root.mkdir(parents=True, exist_ok=True)
        self._file(change.id).write_text(change.model_dump_json())
        return change

    def get(self, change_id: str) -> Change:
        try:
            return Change.model_validate_json(self._file(change_id).read_text())
        except (OSError, ValueError):  # gone, unreadable, or not a change any more
            raise ChangeError(f"no change {change_id}", "change.missing") from None

    def propose(self, chat_id: str, path: Path, shown_path: str, after: str) -> Change:
        before = _read(path)
        if before is not None:
            # Lines end in "\n", as _read gives `before`: "\r\n" the model pasted would
            # show every line changed; the file gets its own line ending when written
            # (_write). A new file is written as the model wrote it (a .bat needs CRLF).
            after = after.replace("\r\n", "\n")
        return self.save(Change(chat_id=chat_id, path=str(path), shown_path=shown_path, before=before, after=after))

    def apply(self, change_id: str) -> Change:
        change = self.get(change_id)
        if change.status != "pending":
            raise ChangeError(f"this change is already {change.status}", "change.decided")
        path = Path(change.path)
        if _io(change, _read, path) != change.before:
            change.status = "rejected"
            self.save(change)
            raise ChangeError(
                f"{change.shown_path} changed after the proposal was made; nothing was written",
                "change.stale", path=change.shown_path,
            )
        _io(change, _write, path, change.after)
        change.status = "applied"
        return self.save(change)

    def reject(self, change_id: str) -> Change:
        change = self.get(change_id)
        if change.status == "pending":
            change.status = "rejected"
            self.save(change)
        return change

    def undo(self, change_id: str) -> Change:
        change = self.get(change_id)
        if change.status != "applied":
            raise ChangeError("only applied changes can be undone", "change.not_applied")
        path = Path(change.path)
        if _io(change, _read, path) != change.after:
            raise ChangeError(
                f"{change.shown_path} was edited after this change; undo would lose that edit",
                "change.edited_since", path=change.shown_path,
            )
        if change.before is None:
            _io(change, Path.unlink, path)
        else:
            _io(change, _write, path, change.before)
        change.status = "undone"
        return self.save(change)


class ChangeView(BaseModel):
    """What the UI shows for a proposed file change."""

    id: str
    path: str
    diff: str
    added: int
    removed: int
    new_file: bool
    status: Status
    risks: list[str] = []  # why the user is asked in a folder that does not ask (agent/guard.py)


def view(change: Change, risks: Sequence[str] = ()) -> ChangeView:
    summary = change.summary()
    return ChangeView(
        id=change.id,
        path=change.shown_path,
        diff=change.diff,
        added=summary["added"],
        removed=summary["removed"],
        new_file=summary["new_file"],
        status=change.status,
        risks=list(risks),
    )
