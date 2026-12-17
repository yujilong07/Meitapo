"""Facts about a project that Meitapo finds exactly, for the model to reason from.

A small model guesses where things are (`from models import db` when db lives in
models/review.py). Looking it up is cheap and certain, in any language: definitions
are found with patterns that cover the common keywords (def, class, function, const,
fn, func, struct, …), not with a parser per language.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

CODE_SUFFIXES = {
    ".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".go", ".rs", ".rb", ".php", ".java",
    ".kt", ".cs", ".swift", ".c", ".h", ".cpp", ".hpp", ".lua", ".dart",
}  # fmt: skip
# Text a person reads, never a program: a command that runs one of these is not a start.
DOCUMENT_SUFFIXES = {".txt", ".md", ".rst", ".csv", ".log"}
SKIP_DIRS = {".venv", "venv", "env", "node_modules", "target", "__pycache__", "dist", "build"}
MAX_FILES = 200
MAX_NAMES = 15  # per file, in the outline

_KEYWORD_DEFINITION = (
    r"(?:export\s+)?(?:default\s+)?(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?"
    r"(?:def|class|function\*?|const|let|var|fn|func(?:\s*\([^)]*\))?|type|struct|interface|enum|trait|module)"
    r"\s+"
)
_TOP_LEVEL = re.compile(rf"^(?:{_KEYWORD_DEFINITION}(\w+)|(\w+)\s*(?::[^=\n]*)?=(?!=))", re.M)
_ERROR_NAMES = re.compile(
    r"'(\w+)'|\"(\w+)\"|`(\w+)`|\b(\w+) is not defined|undefined: (\w+)|cannot find (?:symbol|name) (\w+)"
)


def code_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        out += [Path(folder) / n for n in sorted(names) if Path(n).suffix in CODE_SUFFIXES]
        if len(out) >= MAX_FILES:
            break
    return out[:MAX_FILES]


def top_level_names(source: str) -> list[str]:
    """Names a file defines at its top level (not indented), in order."""
    names: dict[str, None] = {}
    for match in _TOP_LEVEL.finditer(source):
        name = match.group(1) or match.group(2)
        if name and not name.startswith("__"):
            names.setdefault(name)
    return list(names)


def outline(root: Path) -> str:
    """The project's code files and what each defines, for the model."""
    lines = []
    for path in code_files(root):
        relative = path.relative_to(root).as_posix()
        names = top_level_names(_read(path))
        shown = ", ".join(names[:MAX_NAMES]) + (", …" if len(names) > MAX_NAMES else "")
        lines.append(f"- {relative}{_import_name(relative)}: {shown or 'no top-level definitions'}")
    if not lines:
        return ""
    return "The project's code files and the names each defines at the top level:\n" + "\n".join(lines) + "\n"


def definitions(output: str, root: Path) -> str:
    """Where the names in an error message are defined in the project, for the model."""
    tail = "\n".join(output.strip().splitlines()[-8:])
    wanted: dict[str, None] = {}
    for match in _ERROR_NAMES.finditer(tail):
        name = next((g for g in match.groups() if g), "")
        if len(name) > 1 and not name.isdigit():
            wanted.setdefault(name)
    if not wanted:
        return ""
    found = []
    files = [(path, _read(path)) for path in code_files(root)]
    for name in list(wanted)[:6]:
        pattern = re.compile(rf"^[ \t]*(?:{_KEYWORD_DEFINITION}{name}\b|{name}\s*(?::[^=\n]*)?=(?!=))", re.M)
        places = [
            f"{path.relative_to(root).as_posix()}{_import_name(path.relative_to(root).as_posix())} line "
            f"{source.count(chr(10), 0, match.start()) + 1}"
            for path, source in files
            for match in [pattern.search(source)]
            if match
        ]
        found.append(f"- {name}: defined in {', '.join(places[:3])}" if places else f"- {name}: not defined in the project")
    return "Where the names in the error are defined:\n" + "\n".join(found) + "\n"


def _import_name(relative: str) -> str:
    """For Python, the name to import a file by (folders without __init__.py fool small
    models): ` (import as models.review)`."""
    if not relative.endswith(".py"):
        return ""
    parts = relative[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return f" (import as {'.'.join(parts)})" if parts and all(p.isidentifier() for p in parts) else ""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
