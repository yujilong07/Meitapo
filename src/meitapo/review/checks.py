"""Deterministic checks that run before the model: exact, free and fast.

The model then explains these and looks for what tools cannot see. Only
tools already on the machine are used; nothing is installed.
"""

from __future__ import annotations

import ast
import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CheckFinding:
    path: str  # relative to the repository
    line: int | None
    severity: str
    title: str
    source: str  # "python", "ruff"
    explanation: str = ""  # English fallback; the UI shows its own text for `code`
    code: str = ""  # e.g. "py.mutable_default"


def run_checks(repo: Path, paths: list[str]) -> list[CheckFinding]:
    python = [p for p in paths if p.endswith(".py") and (repo / p).is_file()]
    found = _python_syntax(repo, python)
    broken = {f.path for f in found}
    found += [f for p in python if p not in broken for f in _python_pitfalls(repo, p)]
    ruff = _ruff(repo, python)
    seen = {(f.path, f.line) for f in found}
    return found + [f for f in ruff if (f.path, f.line) not in seen]


def _python_syntax(repo: Path, paths: list[str]) -> list[CheckFinding]:
    found = []
    for path in paths:
        try:
            compile((repo / path).read_text(encoding="utf-8", errors="replace"), path, "exec")
        except SyntaxError as exc:
            found.append(CheckFinding(path, exc.lineno, "bug", f"Syntax error: {exc.msg}", "python"))
    return found


def _python_pitfalls(repo: Path, path: str) -> list[CheckFinding]:
    """Classic Python mistakes, found exactly with the syntax tree (no tools needed).
    Small models miss these often (Qwen3 1.7B missed both of the first two)."""
    tree = ast.parse((repo / path).read_text(encoding="utf-8", errors="replace"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for default in [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]:
                if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                    found.append(CheckFinding(
                        path, default.lineno, "bug", f"Mutable default argument in {node.name}()", "python",
                        "A default like [] or {} is created once, when the function is defined, and then shared by "
                        "every call: items added in one call stay for the next. Use None as the default and create "
                        "a new list inside the function: `if items is None: items = []`.",
                    code="py.mutable_default",
                ))  # fmt: skip
        elif isinstance(node, ast.ExceptHandler):
            if node.type is None:
                found.append(CheckFinding(
                    path, node.lineno, "bug", "Bare except:", "python",
                    "`except:` also catches KeyboardInterrupt and SystemExit and hides real bugs. Catch the "
                    "exceptions you expect, e.g. `except (ValueError, SyntaxError):`.",
                    code="py.bare_except",
                ))  # fmt: skip
            elif len(node.body) == 1 and isinstance(node.body[0], ast.Pass):
                found.append(CheckFinding(
                    path, node.lineno, "suggestion", "Exception silently ignored", "python",
                    "`except ...: pass` makes failures invisible. At least log the error, or handle it.",
                    code="py.swallowed",
                ))  # fmt: skip
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
            found.append(CheckFinding(
                path, node.lineno, "security", f"{node.func.id}() runs arbitrary code", "python",
                f"{node.func.id}() executes any Python it is given; with user input that is full control of the "
                "program. For numbers use int()/float(); for literals ast.literal_eval(); for formulas a parser.",
                    code="py.eval",
                ))  # fmt: skip
    return sorted(found, key=lambda f: f.line or 0)


def _ruff_binary(repo: Path) -> str | None:
    """Meitapo's own ruff, else the one on the user's PATH. Never a program the reviewed repository brings: its
    `.venv/bin/ruff` would run on the press of "Review", with no question and outside the sandbox."""
    own = Path(sys.executable).parent / ("ruff.exe" if sys.platform == "win32" else "ruff")
    if own.is_file():
        return str(own)
    found = shutil.which("ruff")
    if found is None:
        return None
    path = Path(found).resolve()  # a relative entry of PATH is taken here, not in the repository
    return None if path.is_relative_to(repo) else str(path)


def _ruff(repo: Path, paths: list[str]) -> list[CheckFinding]:
    ruff = _ruff_binary(repo)
    if not ruff or not paths:
        return []
    try:
        result = subprocess.run(
            [ruff, "check", "--output-format", "json", "--no-cache", "--exit-zero", *paths],
            cwd=repo, capture_output=True, text=True, timeout=60, check=False,
        )  # fmt: skip
        items = json.loads(result.stdout or "[]")
    except (OSError, subprocess.SubprocessError, ValueError):
        return []
    found = []
    for item in items:
        code = item.get("code") or ""
        # Pyflakes (F) and syntax-level (E9) codes are real errors; S is bandit security.
        severity = "bug" if code.startswith(("F", "E9")) else "security" if code.startswith("S") else "style"
        path = Path(item.get("filename", "")).resolve()
        relative = path.relative_to(repo).as_posix() if path.is_relative_to(repo) else str(path)
        line = (item.get("location") or {}).get("row")
        found.append(CheckFinding(relative, line, severity, f"{code}: {item.get('message', '')}", "ruff"))
    return found
