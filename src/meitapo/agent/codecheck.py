"""What is wrong with a file the model just wrote, read from the files alone: no model,
nothing run. The result of the write says it at once, so the model fixes it while the
file is in front of it, as Claude Code's hooks and Delegatus's builders do with their
checks after an edit.

A small model writes a whole layer that cannot run: a syntax error in a file it marked
as done, imports of the project's modules it never wrote (`app.db.session`), a name its
own module does not have (`check_slot_availability` from rules.py), and functions whose
body is `pass` ("logic handled elsewhere"). Each is a fact the app can state exactly.

Python only for now: imports and names are read with `ast`. A module outside the project
(fastapi, sqlalchemy) is never judged: only names the project itself holds.
"""

from __future__ import annotations

import ast
from pathlib import Path

MAX_PROBLEMS = 6  # per file: the first ones; more would bury them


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
        return [f"line {exc.lineno}: syntax error: {exc.msg}"]
    found = _stubs(tree) + _imports(tree, path, top)
    return found[:MAX_PROBLEMS]


def report(path: Path, content: str, top: Path, shown: str) -> str:
    """The sentence appended to a write's result, or "" when nothing is wrong."""
    found = problems(path, content, top)
    if not found:
        return ""
    lines = "\n".join(f"- {p}" for p in found)
    return f"\nProblems in {shown} (found by reading the files, nothing was run):\n{lines}\nBefore going on, write what is missing or correct the file."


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


def _imports(tree: ast.Module, path: Path, top: Path) -> list[str]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level:
                base = path.parent
                for _ in range(node.level - 1):
                    base = base.parent
                parts = node.module.split(".") if node.module else []
                module = _resolve(base, parts)
                label = "." * node.level + (node.module or "")
            else:
                if not node.module:
                    continue
                parts = node.module.split(".")
                root = _package_root(path, parts[0], top)
                if root is None:
                    continue  # not one of the project's own packages
                module = _resolve(root, parts)
                label = node.module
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
