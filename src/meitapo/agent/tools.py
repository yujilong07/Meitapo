"""Tools the model can call on the shared folders.

Reading tools run at once. Writing tools only produce a proposed change
(a diff) that waits for the user's approval. Every result is plain text for
the model, kept short: a slow CPU reads ~15 tokens a second, so a whole
large file in the context would cost minutes.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from meitapo.agent.changes import Change, ChangeLog
from meitapo.agent.workspace import PathError, Workspace, display, names, resolve

MAX_FILE_BYTES = 1_000_000
READ_LINES = 300
LIST_LIMIT = 200
MATCH_LIMIT = 50
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache"}
WRITE_TOOLS = {"write_file", "edit_file"}


def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


_PATH = {"type": "string", "description": "<folder>/<relative path>"}
TOOL_SPECS = [
    _fn("list_dir", "List files and folders.", {"path": _PATH}, ["path"]),
    _fn(
        "read_file",
        f"Read a text file, {READ_LINES} lines at a time.",
        {"path": _PATH, "start_line": {"type": "integer", "description": "first line to read, from 1"}},
        ["path"],
    ),
    _fn(
        "search_files",
        "Find lines containing a text (case-insensitive) in files under a folder.",
        {"text": {"type": "string"}, "path": _PATH},
        ["text", "path"],
    ),
    _fn(
        "write_file",
        "Create a file or replace its whole content. The user must approve.",
        {"path": _PATH, "content": {"type": "string"}},
        ["path", "content"],
    ),
    _fn(
        "edit_file",
        "Replace one exact, unique piece of text in a file. The user must approve.",
        {"path": _PATH, "old_text": {"type": "string"}, "new_text": {"type": "string"}},
        ["path", "old_text", "new_text"],
    ),
]


def system_prompt(workspaces: tuple[Workspace, ...]) -> str:
    """Kept short and action-oriented: small models echo rule-like sentences
    instead of following them (measured with Qwen3 1.7B)."""
    named = names(workspaces)
    folders = "\n".join(
        f"- {name}/ ({'read and write' if ws.access == 'write' else 'read only'})" for name, ws in named.items()
    )
    example = f"{next(iter(named))}/notes.txt"
    return (
        "You are Meitapo, a helpful assistant on the user's own computer. "
        "You have tools for the files in these folders:\n"
        f"{folders}\n"
        f"Every path starts with the folder name, for example {example}. "
        "When the user asks about files, call read_file, list_dir or search_files and answer from what you read. "
        "When the user asks to change a file, call read_file first, then edit_file (or write_file for a new file). "
        "The user sees each change and approves it; after that, tell them briefly what you changed. "
        "Reply in the user's language."
    )


@dataclass
class ToolResult:
    output: str  # what the model reads next
    change: Change | None = None  # a proposed write, waiting for approval
    failed: bool = False


class Toolbox:
    def __init__(self, workspaces: tuple[Workspace, ...], changes: ChangeLog, chat_id: str) -> None:
        self.workspaces = workspaces
        self.changes = changes
        self.chat_id = chat_id

    def run(self, name: str, arguments: str) -> ToolResult:
        try:
            args = json.loads(arguments or "{}")
            if not isinstance(args, dict):
                raise ValueError("arguments must be a JSON object")
            handler = getattr(self, f"_{name}", None)
            if name not in {spec["function"]["name"] for spec in TOOL_SPECS} or handler is None:
                raise ValueError(f"unknown tool {name}")
            return handler(**args)
        except (PathError, ValueError, TypeError, OSError) as exc:
            return ToolResult(f"Error: {exc}", failed=True)

    # -- reading ----------------------------------------------------------------

    def _list_dir(self, path: str = ".") -> ToolResult:
        _, target = resolve(self.workspaces, path)
        if not target.is_dir():
            raise ValueError(f"{path} is not a folder")
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        lines = []
        for entry in entries[:LIST_LIMIT]:
            if entry.is_dir():
                lines.append(f"{entry.name}/")
            else:
                lines.append(f"{entry.name}  ({_size(entry)})")
        more = f"\n… and {len(entries) - LIST_LIMIT} more" if len(entries) > LIST_LIMIT else ""
        header = display(self.workspaces, target) + "/"
        return ToolResult(f"{header}\n" + ("\n".join(lines) or "(empty)") + more)

    def _read_file(self, path: str, start_line: int = 1) -> ToolResult:
        _, target = resolve(self.workspaces, path)
        text = _text(target)
        lines = text.splitlines()
        start = max(1, int(start_line))
        chunk = lines[start - 1 : start - 1 + READ_LINES]
        end = start + len(chunk) - 1
        header = f"{display(self.workspaces, target)} — lines {start}-{end} of {len(lines)}"
        more = f"\n[more: read_file with start_line={end + 1}]" if end < len(lines) else ""
        return ToolResult(header + "\n" + "\n".join(chunk) + more)

    def _search_files(self, text: str, path: str = ".") -> ToolResult:
        _, root = resolve(self.workspaces, path)
        needle = text.lower()
        if not needle:
            raise ValueError("empty search text")
        matches: list[str] = []
        for folder, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
            for file in sorted(files):
                full = Path(folder) / file
                try:
                    content = _text(full)
                except ValueError:
                    continue  # binary or too big
                for number, line in enumerate(content.splitlines(), 1):
                    if needle in line.lower():
                        matches.append(f"{display(self.workspaces, full)}:{number}: {line.strip()[:200]}")
                        if len(matches) >= MATCH_LIMIT:
                            return ToolResult("\n".join(matches) + f"\n[stopped at {MATCH_LIMIT} matches]")
        return ToolResult("\n".join(matches) or "no matches")

    # -- writing (proposals) ------------------------------------------------------------

    def _write_file(self, path: str, content: str) -> ToolResult:
        _, target = resolve(self.workspaces, path, write=True)
        if target.is_dir():
            raise ValueError(f"{path} is a folder")
        if target.exists():
            _text(target)  # refuse to overwrite binary or huge files
        return self._propose(target, content)

    def _edit_file(self, path: str, old_text: str, new_text: str) -> ToolResult:
        _, target = resolve(self.workspaces, path, write=True)
        current = _text(target)
        count = current.count(old_text) if old_text else 0
        if count != 1:
            found = "not found" if count == 0 else f"found {count} times; include more surrounding text"
            raise ValueError(f"old_text must appear exactly once in {path}: {found}")
        return self._propose(target, current.replace(old_text, new_text, 1))

    def _propose(self, target: Path, after: str) -> ToolResult:
        change = self.changes.propose(self.chat_id, target, display(self.workspaces, target), after)
        if change.before == after:
            self.changes.reject(change.id)
            return ToolResult("No change: the file already has this content.")
        return ToolResult("Waiting for the user's approval.", change=change)


def _size(path: Path) -> str:
    try:
        n = path.stat().st_size
    except OSError:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def _text(path: Path) -> str:
    if not path.is_file():
        raise ValueError(f"{path.name} is not a file")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path.name} is larger than {MAX_FILE_BYTES // 1_000_000} MB")
    data = path.read_bytes()
    if b"\0" in data[:8192]:
        raise ValueError(f"{path.name} is a binary file")
    return data.decode("utf-8", errors="replace")
