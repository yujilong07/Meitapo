"""Unified diffs (as git prints them) split into files and hunks.

The model reviews one file at a time and must point at lines, so each file
can render itself with new-file line numbers in front of every line.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Literal

FileStatus = Literal["added", "modified", "deleted", "renamed"]
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")

# Changes nobody reviews line by line.
SKIP_SUFFIXES = (".lock", ".min.js", ".min.css", ".map", ".svg", ".png", ".jpg", ".jpeg", ".gif", ".ico", ".woff2", ".gguf")
SKIP_NAMES = {"package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock", "Cargo.lock", "go.sum"}
SKIP_DIRS = {"node_modules", "dist", "build", "vendor", "__pycache__", ".venv"}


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

    def skip_reason(self) -> str | None:
        name = self.path.rsplit("/", 1)[-1]
        if self.binary:
            return "binary"
        if self.status == "deleted":
            return "deleted"
        if name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES) or SKIP_DIRS & set(self.path.split("/")[:-1]):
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


def parse_diff(text: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    hunk: Hunk | None = None
    for line in text.splitlines():
        if line.startswith("diff --git "):
            match = re.match(r"diff --git a/(.*) b/(.*)$", line)
            path = match.group(2) if match else line.split()[-1]
            current = FileDiff(path=path)
            files.append(current)
            hunk = None
        elif current is None:
            continue
        elif hunk is None and line.startswith("new file mode"):
            current.status = "added"
        elif hunk is None and line.startswith("deleted file mode"):
            current.status = "deleted"
        elif hunk is None and line.startswith("rename from "):
            current.status, current.old_path = "renamed", line[len("rename from ") :]
        elif hunk is None and line.startswith("rename to "):
            current.path = line[len("rename to ") :]
        elif line.startswith("Binary files ") or line.startswith("GIT binary patch"):
            current.binary = True
        elif hunk is None and (line.startswith("--- ") or line.startswith("+++ ")):
            continue
        elif match := _HUNK.match(line):
            hunk = Hunk(header=line, new_start=int(match.group(1)))
            current.hunks.append(hunk)
        elif hunk is not None and line[:1] in ("+", "-", " "):
            hunk.lines.append(line)
        elif hunk is not None and line == "":
            hunk.lines.append(" ")  # an empty context line some tools print without its space
    return files
