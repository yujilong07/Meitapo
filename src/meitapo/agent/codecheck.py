"""What is wrong with a file the model just wrote, read from the files alone: no model,
nothing run. The result of the write says it at once, so the model fixes it while the
file is in front of it, as Claude Code's hooks and Delegatus's builders do with their
checks after an edit.

A small model writes a whole layer that cannot run: a syntax error in a file it marked
as done, imports of the project's modules it never wrote (`app.db.session`), a name its
own module does not have (`check_slot_availability` from rules.py), and functions whose
body is `pass` ("logic handled elsewhere"). Each is a fact the app can state exactly.

A change can also break the files that use it: DeskFlow's model renamed validate_slot to
is_within_opening_hours in rules.py, and booking.py, which imported the old name, broke
and was rewritten in turn. So a change that removes names other files of the project
import names those files (`importers`).

Python only for now: imports and names are read with `ast`. A module outside the project
(fastapi, sqlalchemy) is never judged: only names the project itself holds.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

from meitapo.agent import facts

MAX_PROBLEMS = 6  # per file: the first ones; more would bury them
MAX_IMPORTERS = 8  # files named as broken by a change; more are counted
# What marks a project's folder, where its files are looked through for importers.
PROJECT_MARKS = (".git", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")


def problems(path: Path, content: str, top: Path) -> list[str]:
    """Problems in `content`, written to `path`; `top` bounds the search for the project's
    own packages (the project's folder, or the home folder)."""
    if path.suffix != ".py":
        return []
    if not content.strip():
        return ["the file is empty"]
    try:
        tree = ast.parse(content)
    except SyntaxError as exc:
        return [f"line {exc.lineno}: syntax error: {exc.msg}{_around(content, exc.lineno)}"]
    found = _stubs(tree) + _imports(tree, path, top)
    return found[:MAX_PROBLEMS]


SHOWN_AROUND = 3  # lines shown before and after a syntax error's line
SHOWN_LINE_CHARS = 160


def _around(content: str, line: int | None) -> str:
    """The lines around `line`, numbered, the line itself marked. A model told only
    "line 18: '[' was never closed" sent the same edit three times (Qwen3 1.7B); the lines
    show what is there: the missing bracket, and the copy of the code its edit left."""
    lines = content.splitlines()
    if not line or not 1 <= line <= len(lines):
        return ""
    first, last = max(1, line - SHOWN_AROUND), min(len(lines), line + SHOWN_AROUND)
    width = len(str(last))
    shown = [
        f"  {'>' if n == line else ' '} {n:>{width}} | {lines[n - 1][:SHOWN_LINE_CHARS]}" for n in range(first, last + 1)
    ]
    return "\n" + "\n".join(shown)


def parses(path: Path, content: str) -> bool | None:
    """Whether `content` parses in `path`'s language; None where the app cannot tell."""
    if path.suffix != ".py":
        return None
    try:
        ast.parse(content)
    except (SyntaxError, ValueError):
        return False
    return True


def report(
    path: Path, content: str, top: Path, shown: str, before: str | None = None, project: Path | None = None
) -> str:
    """The sentences appended to a write's result, or "" when nothing is wrong. `before`:
    the file's content before the change, to name the files that used what it removed;
    `project`: the chat's project folder, if it has one (see `importers`)."""
    found = problems(path, content, top)
    text = ""
    if found:
        lines = "\n".join(f"- {p}" for p in found)
        text = f"\nProblems in {shown} (found by reading the files, nothing was run):\n{lines}\nBefore going on, write what is missing or correct the file."
    broken = importers(path, before, content, top, project) if before else []
    if broken:
        lines = "\n".join(f"- {b}" for b in broken)
        text += (
            f"\nThis change removed names that other files of the project import from {shown}; they fail now:\n"
            f"{lines}\nKeep those names in {shown}, or change those files to the new names."
        )
    return text


def importers(path: Path, before: str, after: str, top: Path, project: Path | None = None) -> list[str]:
    """The project's files that import a name `before` defined and `after` does not:
    `app/booking.py line 1: validate_slot`. Empty when nothing was removed, when either
    version cannot be read, or the file is in no project: not in `project` (a project's
    chat) nor in a folder with a .git or a manifest."""
    if path.suffix != ".py":
        return []
    old, new = _defined_in(before), _defined_in(after)
    if old is None or new is None or not (removed := old - new):
        return []
    if project is None or not path.is_relative_to(project):
        project = _project_folder(path, top)
    if project is None:
        return []
    target = path.resolve()
    found = []
    others = [f for f in facts.code_files(project) if f.suffix == ".py" and f.resolve() != target]
    for other in others:
        try:
            tree = ast.parse(other.read_text(errors="replace"))
        except (OSError, SyntaxError, ValueError):
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            module = _module_of(node, other, top)
            if module is None or module.resolve() != target:
                continue
            names = [a.name for a in node.names if a.name in removed]
            if names:
                found.append(f"{other.relative_to(project).as_posix()} line {node.lineno}: {', '.join(names)}")
    if len(found) > MAX_IMPORTERS:
        found = found[:MAX_IMPORTERS] + [f"and {len(found) - MAX_IMPORTERS} more"]
    return found


def _defined_in(source: str) -> set[str] | None:
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return None
    names: set[str] = set()
    if not _collect(tree.body, names) or "__getattr__" in names:
        return None
    return names


def _project_folder(path: Path, top: Path) -> Path | None:
    """The nearest folder above `path`, up to `top`, that is a project (PROJECT_MARKS)."""
    for folder in path.parents:
        if any((folder / mark).exists() for mark in PROJECT_MARKS):
            return folder
        if folder == top or folder == folder.parent:
            return None
    return None


def _stubs(tree: ast.Module) -> list[str]:
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if any(_name(d) in ("abstractmethod", "overload") for d in node.decorator_list):
            continue
        body = [s for s in node.body if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))]
        if not body:
            continue  # a docstring only: a protocol's method
        if len(body) == 1 and isinstance(body[0], ast.Pass):
            out.append(f"line {node.lineno}: {node.name}() does nothing (its body is `pass`)")
        elif len(body) == 1 and isinstance(body[0], ast.Raise) and _name(body[0].exc) == "NotImplementedError":
            out.append(f"line {node.lineno}: {node.name}() is not written (it raises NotImplementedError)")
        elif isinstance(body[-1], ast.Pass) and len(body) > 1:
            out.append(f"line {body[-1].lineno}: {node.name}() ends in `pass` where its work should be")
    return out


def _name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


def _module_of(node: ast.ImportFrom, path: Path, top: Path) -> Path | None:
    """The project's file (or package folder) a `from ... import` in `path` reads, or None:
    not found, or a package from elsewhere."""
    if node.level:
        base = path.parent
        for _ in range(node.level - 1):
            base = base.parent
        return _resolve(base, node.module.split(".") if node.module else [])
    if not node.module:
        return None
    parts = node.module.split(".")
    root = _package_root(path, parts[0], top)
    return _resolve(root, parts) if root is not None else None


def _imports(tree: ast.Module, path: Path, top: Path) -> list[str]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if not node.level and (not node.module or _package_root(path, node.module.split(".")[0], top) is None):
                continue  # not one of the project's own packages
            module = _module_of(node, path, top)
            label = "." * node.level + (node.module or "")
            if module is None:
                out.append(f"line {node.lineno}: imports {label}, which is not in the project (no such file)")
                continue
            if module.is_dir():
                continue  # a namespace package: its names are modules
            names = _defined(module)
            if names is None:
                continue
            for alias in node.names:
                if alias.name == "*" or alias.name in names:
                    continue
                if _resolve(module.parent, [alias.name]) is not None and module.name == "__init__.py":
                    continue  # a submodule of the package
                out.append(f"line {node.lineno}: {module.name} has no {alias.name} (imported from {label})")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                parts = alias.name.split(".")
                root = _package_root(path, parts[0], top)
                if root is not None and _resolve(root, parts) is None:
                    out.append(f"line {node.lineno}: imports {alias.name}, which is not in the project (no such file)")
    return out


def _package_root(path: Path, name: str, top: Path) -> Path | None:
    """The nearest folder above `path` (up to `top`) that holds the package or module
    `name`: where the project's own imports start. None for a package from elsewhere."""
    for folder in path.parents:
        if (folder / name).is_dir() or (folder / f"{name}.py").is_file():
            return folder
        if folder == top or folder == folder.parent:
            return None
    return None


def _resolve(base: Path, parts: list[str]) -> Path | None:
    """The file (or package folder) `parts` names under `base`, if it exists."""
    target = base.joinpath(*parts) if parts else base
    if target.with_suffix(".py").is_file() and parts:
        return target.with_suffix(".py")
    if (target / "__init__.py").is_file():
        return target / "__init__.py"
    if target.is_dir():
        return target
    return None


def _defined(module: Path) -> set[str] | None:
    """Names a module defines at its top level; None when it cannot be told (it does not
    parse, or it makes names at run time)."""
    try:
        tree = ast.parse(module.read_text(errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return None
    names: set[str] = set()
    if not _collect(tree.body, names):
        return None
    if "__getattr__" in names:
        return None
    return names


def _collect(body: list[ast.stmt], names: set[str]) -> bool:
    """Add the names `body` defines; also under `if`, `try` and `with` (an `if
    TYPE_CHECKING:` import, a fallback import). False when a star import hides them."""
    for node in body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                names.update(n.id for n in ast.walk(target) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if any(a.name == "*" for a in node.names):
                return False
            names.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, (ast.If, ast.Try, ast.With, ast.For, ast.While)):
            inner = [*node.body, *getattr(node, "orelse", []), *getattr(node, "finalbody", [])]
            inner += [s for h in getattr(node, "handlers", []) for s in h.body]
            if not _collect(inner, names):
                return False
    return True


# Whole-line comment marks by file type. A mark that is code in some language (`#include`)
# is used only for the types where it is a comment; a type not listed is never judged.
# C-like types: `//` lines and `/* ... */` blocks that start a line (a `*` line is a comment
# only inside one: `*p = 6;` is code).
_C_LIKE = (
    ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".c", ".h", ".cc", ".cpp", ".hpp", ".java", ".go",
    ".rs", ".cs", ".kt", ".swift", ".scala", ".dart", ".php", ".css", ".scss",
)
_LINE_COMMENTS = {
    **dict.fromkeys((".sh", ".bash", ".rb", ".pl", ".r", ".yaml", ".yml", ".toml", ".cfg", ".ini"), "#"),
    **dict.fromkeys(_C_LIKE, "//"),
    **dict.fromkeys((".sql", ".lua", ".hs"), "--"),
}
# Comments that tools read, so changing one changes what a check or a build does.
_DIRECTIVE = re.compile(
    r"^#!|coding[:=]|\b(?:type|noqa|pylint|pyright|mypy|fmt|isort|pragma|nosec|ruff|rubocop|shellcheck)\b"
    r"|go:|\+build|@ts-|eslint|prettier|istanbul|NOLINT|tslint|jshint|biome-ignore|c8 ignore|clippy",
)


def same_code(path: Path, before: str, after: str) -> bool:
    """Whether a change touched only comments and blank space, so the code runs exactly
    as before (a small model "fixed" a failing test by deleting a comment line). A comment
    tools read (`# noqa`, `//go:build`) is code. False when unsure: a file type not known,
    or Python that does not tokenize."""
    if before == after:
        return False  # no change at all is said elsewhere
    if path.suffix == ".py":
        tokens = _python_tokens(after)
        return tokens is not None and _python_tokens(before) == tokens
    mark = _LINE_COMMENTS.get(path.suffix.lower())
    if mark is None:
        return False
    return _code_lines(before, mark) == _code_lines(after, mark)


def _code_lines(text: str, mark: str) -> list[str]:
    kept: list[str] = []
    in_block = False
    for line in text.splitlines():
        stripped = line.strip()
        if in_block or (mark == "//" and stripped.startswith("/*")):
            in_block = "*/" not in stripped
            if not _DIRECTIVE.search(stripped):
                continue
        if not stripped or (stripped.startswith(mark) and not _DIRECTIVE.search(stripped)):
            continue
        kept.append(stripped)
    return kept


def _python_tokens(text: str) -> list[tuple[int, str]] | None:
    skipped = {tokenize.NL, tokenize.ENCODING}
    try:
        return [
            (t.type, t.string)
            for t in tokenize.generate_tokens(io.StringIO(text).readline)
            if t.type not in skipped and not (t.type == tokenize.COMMENT and not _DIRECTIVE.search(t.string))
        ]
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
