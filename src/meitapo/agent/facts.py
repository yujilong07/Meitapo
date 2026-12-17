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

from meitapo import secretfiles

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


# A setting read from the environment, by the ways programs do it: `os.getenv("X")`, `os.environ["X"]`,
# `environ.get('X')`, `process.env.X`, `process.env['X']`, `os.Getenv("X")`, `env::var("X")`, `ENV["X"]`,
# `System.getenv("X")`. The name is upper case with a word or more: a program's own constant is not one.
_ENV_NAME = r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+|[A-Z]{3,}[A-Z0-9]*"
_SETTING_READ = re.compile(
    rf"(?:getenv|Getenv|environ(?:\.get|\.fetch)?|env::var|ENV(?:\.fetch)?|process\.env)\s*[\[(]\s*['\"]({_ENV_NAME})['\"]"
    rf"|process\.env\.({_ENV_NAME})\b"
)
# What follows a read, when the code gives the setting a value of its own: `, "x"` (getenv, environ.get), `|| 'x'`,
# `?? 'x'` (JS), `or "x"` (Python).
_DEFAULT = re.compile(r"\s*(?:,|\|\||\?\?|\bor\b)\s*['\"]([^'\"\n]*)['\"]")
MAX_SETTINGS = 8
MAX_VALUE = 120  # characters of a value that are shown


def settings(output: str, root: Path) -> str:
    """The settings the code reads from the environment, in the files a failure names, with the values the project's
    sample file gives (`.env.example`), for the model. Where a value is set is not in the code: a small model, told the
    engine would not start, changed the code and the packages and never looked at the URL the engine was given.
    The real `.env` is never read (decision 119); the sample is what is meant to be shared."""
    text = output.replace("\\", "/")
    reads: dict[str, str] = {}
    defaults: dict[str, str] = {}  # the value the code itself falls back to
    for path in code_files(root):
        relative = path.relative_to(root).as_posix()
        if relative not in text:
            continue
        source = _read(path)
        for match in _SETTING_READ.finditer(source):
            name = match.group(1) or match.group(2)
            reads.setdefault(name, relative)
            given_default = _DEFAULT.match(source, match.end())
            if given_default and given_default.group(1):
                defaults.setdefault(name, given_default.group(1))
    if not reads:
        return ""
    sample = secretfiles.sample_for(root / ".env")
    given = _sample_values(sample) if sample is not None else {}
    lines = []
    for name, relative in list(reads.items())[:MAX_SETTINGS]:
        value = given.get(name)
        shown = f"{value[:MAX_VALUE]}" if value is not None else "no value in the sample"
        fallback = defaults.get(name)
        if fallback is not None and fallback != value:
            shown += f"; default in the code: {fallback[:MAX_VALUE]} (used only when the setting is not given)"
        lines.append(f"- {name} (read in {relative}): {shown}")
    where = (
        f"the project's sample {sample.name} gives the values and is what a check runs with; the real file is the "
        f"user's, not shown to you, and may differ: change a value in {sample.name}, and say in your answer which "
        "line the user changes in the real file"
        if sample is not None
        else "the project has no sample of the values; the real file is not shown to you"
    )
    return f"Settings the failing code reads from the environment ({where}):\n" + "\n".join(lines) + "\n"


def _sample_values(sample: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in _read(sample).splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip().removeprefix("export ").strip()
        values.setdefault(name, value.strip().strip("'\""))
    return values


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
