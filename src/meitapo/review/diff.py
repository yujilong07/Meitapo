"""Unified diffs (as git prints them) split into files and hunks.

The model reviews one file at a time and must point at lines, so each file
can render itself with new-file line numbers in front of every line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

from meitapo.secretfiles import is_secret

FileStatus = Literal["added", "modified", "deleted", "renamed"]
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# Changes nobody reviews line by line.
SKIP_SUFFIXES = (".lock", ".min.js", ".min.css", ".map", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff2", ".gguf")
SKIP_NAMES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock", "Cargo.lock", "go.sum"}
SKIP_DIRS = {"node_modules", "dist", "build", "vendor", "__pycache__", ".venv"}


def is_generated(path: str) -> bool:
    """A file nobody writes by hand, by where it is and what it is called."""
    name = path.rsplit("/", 1)[-1]
    return name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES) or bool(SKIP_DIRS & set(path.split("/")[:-1]))


@dataclass
class Hunk:
    header: str
    new_start: int
    lines: list[str] = field(default_factory=list)  # each starts with "+", "-" or " "


@dataclass
class FileDiff:
    path: str
    status: FileStatus = "modified"
    old_path: str | None = None
    binary: bool = False
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def additions(self) -> int:
        return sum(1 for h in self.hunks for line in h.lines if line.startswith("+"))

    @property
    def deletions(self) -> int:
        return sum(1 for h in self.hunks for line in h.lines if line.startswith("-"))

    @property
    def secret(self) -> bool:
        """By its name, the one it has or the one it had: its content is not the model's to read."""
        return is_secret(self.path) or bool(self.old_path and is_secret(self.old_path))

    def skip_reason(self) -> str | None:
        if self.secret:
            return "secret"
        if self.binary:
            return "binary"
        if self.status == "deleted":
            return "deleted"
        if is_generated(self.path):
            return "generated"
        if not self.hunks:
            return "no text changes"
        return None

    def patch(self) -> str:
        """The file's part of the diff, for showing to the user."""
        return "\n".join(line for h in self.hunks for line in (h.header, *h.lines))

    def numbered(self, limit: int = 12_000) -> str:
        """The diff for the model: new-file line number before each kept or added line."""
        out: list[str] = []
        for hunk in self.hunks:
            out.append(hunk.header)
            number = hunk.new_start
            for line in hunk.lines:
                if line.startswith("-"):
                    out.append(f"     - {line[1:]}")
                else:
                    mark = "+" if line.startswith("+") else " "
                    out.append(f"{number:4} {mark} {line[1:]}")
                    number += 1
        text = "\n".join(out)
        return text if len(text) <= limit else text[:limit] + "\n[… the rest of this file's diff was cut]"


def without_secrets(text: str) -> str:
    """A diff without the files that hold secrets: what is left may be given to the model. What does not say
    which file it is of is not left."""
    parts = (p for p in re.split(r"(?m)^(?=diff --git )", text) if p.startswith("diff --git "))
    return "".join(part for part in parts if not any(f.secret for f in parse_diff(part)))


def parse_diff(text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    hunk: Hunk | None = None
    # Only a newline ends a line of a diff: a form feed or U+2028 is part of the file's text.
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    for line in (found.removesuffix("\r") for found in lines):
        if line.startswith("diff --git "):
            current = FileDiff(path=_header_path(line[len("diff --git ") :]))
            files.append(current)
            hunk = None
        elif current is None:
            continue
        elif hunk is None and line.startswith("new file mode"):
            current.status = "added"
        elif hunk is None and line.startswith("deleted file mode"):
            current.status = "deleted"
        elif hunk is None and line.startswith("rename from "):
            current.status, current.old_path = "renamed", _unquote(line[len("rename from ") :])
        elif hunk is None and line.startswith("rename to "):
            current.path = _unquote(line[len("rename to ") :])
        elif line.startswith(("Binary files ", "GIT binary patch")):
            current.binary = True
        elif hunk is None and line.startswith(("--- ", "+++ ")):
            # The names here are whole (the header's two names can be split wrongly when
            # a name has " b/" in it); the new one wins, the old one names a deleted file.
            name = _unquote(line[4:].rstrip("\t"))
            if name != "/dev/null":
                current.path = _strip(name, "a/" if line.startswith("-") else "b/")
        elif match := _HUNK.match(line):
            hunk = Hunk(header=line, new_start=int(match.group(1)))
            current.hunks.append(hunk)
        elif hunk is not None and line[:1] in ("+", "-", " "):
            hunk.lines.append(line)
        elif hunk is not None and line == "":
            hunk.lines.append(" ")  # an empty context line some tools print without its space
    return files


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", '"': '"', "\\": "\\", "a": "\a", "b": "\b", "f": "\f", "v": "\v"}


def _unquote(name: str) -> str:
    """A path as git prints it. A name with a tab, newline, quote or backslash (and any
    non-ASCII one, unless core.quotePath is off) comes C-quoted: "a/\\303\\251.py"."""
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name
    out = bytearray()
    inner, i = name[1:-1], 0
    while i < len(inner):
        ch = inner[i]
        if ch == "\\" and i + 1 < len(inner):
            octal = inner[i + 1 : i + 4]
            if len(octal) == 3 and all(c in "01234567" for c in octal):
                out.append(int(octal, 8) & 0xFF)
                i += 4
                continue
            out += _ESCAPES.get(inner[i + 1], inner[i + 1]).encode()
            i += 2
            continue
        out += ch.encode()
        i += 1
    return out.decode("utf-8", errors="replace")


def _strip(name: str, prefix: str) -> str:
    return name[len(prefix) :] if name.startswith(prefix) else name


def _header_path(rest: str) -> str:
    """The new name in a `diff --git a/X b/Y` header (each name may be quoted)."""
    if rest.endswith('"'):
        start = rest.rfind(' "', 0, len(rest) - 1)
        return _strip(_unquote(rest[start + 1 :] if start >= 0 else rest), "b/")
    half = (len(rest) - 1) // 2
    if rest.startswith("a/") and rest[half : half + 3] == " b/" and rest[2:half] == rest[half + 3 :]:
        return rest[2:half]  # the same name twice: split in the middle, whatever it holds
    match = re.match(r'(?:"(?:[^"\\]|\\.)*"|a/.*) b/(.*)$', rest)
    return match.group(1) if match else rest.split()[-1]
