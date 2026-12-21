"""Facts about a project that Meitapo finds exactly, for the model to reason from.

A small model guesses where things are (`from models import db` when db lives in
models/review.py). Looking it up is cheap and certain, in any language: definitions
are found with patterns that cover the common keywords (def, class, function, const,
fn, func, struct, …), not with a parser per language.
"""

from __future__ import annotations

import itertools
import os
import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from meitapo import secretfiles

CODE_SUFFIXES = {
    ".py", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".go", ".rs", ".rb", ".php", ".java",
    ".kt", ".cs", ".swift", ".c", ".h", ".cpp", ".hpp", ".lua", ".dart",
}  # fmt: skip
# Text a person reads, never a program: a command that runs one of these is not a start.
DOCUMENT_SUFFIXES = {".txt", ".md", ".rst", ".csv", ".log"}
SKIP_DIRS = {".venv", "venv", "env", "node_modules", "target", "__pycache__", "dist", "build"}
COMPOSE_FILES = ("compose.yaml", "compose.yml", "docker-compose.yml", "docker-compose.yaml")  # the first there is, is used
MAX_FILES = 200
MAX_LOOKED_AT = 20_000  # entries: the folder may be no project but a user's home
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
    looked_at = 0
    for folder, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
        out += [Path(folder) / n for n in sorted(names) if Path(n).suffix in CODE_SUFFIXES]
        looked_at += len(dirs) + len(names)
        if len(out) >= MAX_FILES or looked_at >= MAX_LOOKED_AT:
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


# A word that may be a path, and one in quotes (with spaces, as a traceback writes it).
_WORD = re.compile(r'"([^"\n]{1,400})"|[\w.@+~:/\\\[\]-]+')
# `app/main.py`, `x.js:3:1`, `X.cs:line 3`, `test_x.py::test_y`
_FILE = re.compile(r"(.*?\w\.[A-Za-z]\w{0,5})(?:(:\d.*|:line)|::.*)?[:.\]]*")
_AT_LINE = re.compile(r"""["']?(?:\(\d|,? (?:on |at )?line \d)""")  # what follows one: `", line 3`, `(3,5)`, ` on line 3`
LONGEST_PATH = 400
# Where a library or the language itself is installed: a file there is not the project's, whatever its name is.
_INSTALLED = re.compile(
    r"/(?:site-packages|dist-packages|node_modules|\.?venv|gems|\.cargo|\.rustup|pkg/mod)/|^/usr/(?!src/)"
    r"|/lib(?:64)?/(?:python|ruby|node)[\d.]*/|/python[\d.]*/lib/",
    re.IGNORECASE,
)
_UNDERLINE = re.compile(r"\s*[~^]+\s*")  # drawn under the code in a traceback: the first to go
_GAP = "[…]"


class _Own:
    """The project's files by the paths an output names them with. One for an output: a log names the same ones again
    and again."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.known: dict[str, str] = {}
        self.code: list[str] | None = None

    def file(self, path: str) -> str:
        """The file that `path` is, by its path in the project, or "". A container has the project in a folder of its own
        (`/app/app/main.py`), so the end of the path tells, unless a library or the language itself is installed there.
        A path that starts nowhere may be from a folder of the project, or a name alone (a JVM's): the one code file
        that ends so."""
        if path not in self.known:
            self.known[path] = self._find(path) if len(path) <= LONGEST_PATH else ""
        return self.known[path]

    def _find(self, path: str) -> str:
        path = path.replace("\\", "/").removeprefix(f"{self.root.as_posix()}/")
        parts = [part for part in re.split(r"[/:]+", path) if part not in ("", ".", "..")]
        if _INSTALLED.search("/" + "/".join(parts)):
            return ""
        ends = ("/".join(parts[n:]) for n in range(len(parts)))
        if found := next((end for end in ends if os.path.isfile(self.root / end)), ""):
            return found
        if path.startswith("/") or ":" in path:
            return ""
        if self.code is None:
            self.code = [file.relative_to(self.root).as_posix() for file in code_files(self.root)]
        same = [file for file in self.code if file.endswith("/" + "/".join(parts))]
        return same[0] if len(same) == 1 else ""

    def named_in(self, text: str) -> Iterator[tuple[str, int, bool]]:
        """Each file that `text` names by a path: the file, where, and whether a line of it is named."""
        for word in _WORD.finditer(text):
            quoted = word.group(1)
            if quoted and "." in quoted and (file := self.file(quoted)):
                yield file, word.start(), _AT_LINE.match(text, word.end()) is not None
                continue
            for one in _WORD.finditer(text, word.start(1), word.end(1)) if quoted else (word,):
                found = _FILE.fullmatch(one.group()) if "." in one.group() and len(one.group()) <= LONGEST_PATH else None
                if found and (file := self.file(found.group(1))):
                    yield file, one.start(), found.group(2) is not None or _AT_LINE.match(text, one.end()) is not None


def own_file(path: str, root: Path) -> str:
    """The project's file that a path in an output names, by its path in the project, or ""."""
    return _Own(root).file(path)


def named_files(output: str, root: Path) -> dict[str, int]:
    """The project's files that an output names by a path, and where it names each last."""
    return {file: at for file, at, _ in _Own(root).named_in(output)}


def end_of(output: str, limit: int, root: Path) -> str:
    """The end of an output, where errors are, in at most `limit` characters, with the lines above it that name a line of
    the project's own files. A long trace ends inside a library; the call that is the project's to change stands above,
    and it was what got cut. What is left out is marked."""
    text = output.strip("\r\n").rstrip()
    if len(text) <= limit:
        return text
    lines = [line for line in text.splitlines() if not _UNDERLINE.fullmatch(line)]
    if len(lines[-1]) + len(_GAP) >= limit:
        return f"{_GAP} {text[len(_GAP) + 1 - limit :]}"
    kept: set[int] = set()
    left = limit - len(_GAP)

    def keep(block: Iterable[int], reserve: int = 0) -> bool:
        nonlocal left
        new = [n for n in block if n not in kept]
        cost = sum(len(lines[n]) + 1 for n in new)
        if kept and cost > left - reserve:
            return False
        left -= cost
        kept.update(new)
        return True

    from_the_end = range(len(lines) - 1, -1, -1)
    for n in from_the_end:  # half of the room is the end's
        if not keep((n,), limit // 2):
            break
    own, told = _Own(root), {lines[n] for n in kept}
    for n in from_the_end:
        if lines[n] in told or not any(at_line for _, _, at_line in own.named_in(lines[n])):
            continue  # what starts again and again writes the same trace each time
        code = n + 1 < len(lines) and _indent(lines[n + 1]) > _indent(lines[n])  # Python shows the line itself below
        if keep((n, n + 1) if code else (n,), len(_GAP) + 1):
            left -= len(_GAP) + 1
            told.add(lines[n])
    for n in from_the_end:  # and what is left is the end's again
        if not keep((n,)):
            break
    shown, before = [], -1
    for n in sorted(kept):
        shown += [_GAP, lines[n]] if n != before + 1 else [lines[n]]
        before = n
    return "\n".join(shown)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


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
# A setting a compose file gives a container: `- NAME=value`, `- "NAME=value"`, `NAME: value`.
_GIVEN = re.compile(rf"""\s*(?:-\s*)?["']?({_ENV_NAME})["']?\s*[=:]\s*(.*)""")
SAMPLE = "the project's sample"  # in the text of `settings` when the sample's values are told
MAX_SETTINGS = 8
MAX_VALUE = 120  # characters of a value that are shown


def settings(output: str, root: Path, contained: bool = False) -> str:
    """The settings the code reads from the environment, in the files a failure names, with the values they get, for the
    model: what the project's sample file gives (`.env.example`) and what a compose file gives the containers
    (`contained`: the output is a container's, so that value is the one the program got). Where a value is set is not in
    the code: a small model, told the engine would not start, changed the code and the packages and never looked at the
    URL the engine was given. The real `.env` is never read (decision 119); the sample is what is meant to be shared."""
    named = named_files(output, root)
    reads: dict[str, str] = {}
    defaults: dict[str, str] = {}  # the value the code itself falls back to
    for path in code_files(root):
        relative = path.relative_to(root).as_posix()
        if relative not in named:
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
    compose = _compose_file(root)
    composed = _composed_values(root / compose) if compose else {}
    lines, where = [], ""
    for name, relative in list(reads.items())[:MAX_SETTINGS]:
        value, inside = given.get(name), composed.get(name, {})
        told = f"{compose} gives the containers " + ", ".join(
            f"{one[:MAX_VALUE] or 'an empty value'} (line{'s' * (len(at) > 1)} {', '.join(at)})" for one, at in inside.items()
        )
        if inside and contained:
            shown = [told]
            value = next(iter(inside)) if len(inside) == 1 else None
        else:
            shown = [value[:MAX_VALUE] if value is not None else "no value in the sample"]
            where = (
                f" ({SAMPLE} {sample.name} gives the values and is what a check runs with; the real file is "
                f"the user's, not shown to you, and may differ: change a value in {sample.name}, and say in your answer "
                "which line the user changes in the real file)"
                if sample is not None
                else " (the project has no sample of the values; the real file is not shown to you)"
            )
        fallback = defaults.get(name)
        if fallback is not None and fallback != value:
            shown.append(f"default in the code: {fallback[:MAX_VALUE]} (used only when the setting is not given)")
        if inside and not contained:
            shown.append(told)
        lines.append(f"- {name} (read in {relative}): {'; '.join(shown)}")
    return f"Settings the failing code reads from the environment{where}:\n" + "\n".join(lines) + "\n"


def _compose_file(root: Path) -> str:
    return next((name for name in COMPOSE_FILES if (root / name).is_file()), "")


def composed_command(root: Path, service: str, ran: Sequence[str]) -> tuple[str, int]:
    """The compose file and the line of it whose `command:` a container of `service` ran: that one is used in place of the
    image's own. ("", 0) when it ran another: the image's, or what the file said before it was changed."""
    file = _compose_file(root)
    key = re.compile(rf"""\s+["']?{re.escape(service)}["']?\s*:\s*(?:&\S+\s*)?""")

    def plain(text: str) -> str:
        return " ".join(re.sub(r"""[\[\]"',]""", " ", text).split())

    words = plain(" ".join(ran))
    lines = [re.split(r"(?:^|\s)#", line)[0] for line in _read(root / file).splitlines()] if file else []
    start = next((n for n, line in enumerate(lines) if key.fullmatch(line)), len(lines))
    for n in range(start + 1, len(lines)):
        if lines[n].strip() and _indent(lines[n]) <= _indent(lines[start]):
            break  # the next service
        if match := re.match(r"\s*command\s*:(.*)", lines[n]):
            items = itertools.takewhile(lambda below: not below.strip() or below.lstrip().startswith("- "), lines[n + 1 :])
            said = plain(match.group(1)) or plain(" ".join(item.strip().removeprefix("- ") for item in items))
            if said and f" {words}".endswith(f" {said}"):
                return file, n + 1
    return "", 0


def _composed_values(compose: Path) -> dict[str, dict[str, list[str]]]:
    """The values a compose file gives its containers for each setting, with the numbers of the lines that do."""
    found: dict[str, dict[str, list[str]]] = {}
    for number, line in enumerate(_read(compose).splitlines(), 1):
        if match := _GIVEN.match(line):
            value = match.group(2).strip()
            value = value[1:].partition(value[0])[0] if value[:1] in ("'", '"') else re.split(r"\s#", value)[0].rstrip("\"' ")
            found.setdefault(match.group(1), {}).setdefault(value, []).append(str(number))
    return found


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
