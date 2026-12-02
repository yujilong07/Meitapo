"""Guided file tasks: the app leads, the model fills in one small piece at a time.

In a free tool loop a small model has to decide everything itself — what
next, when it is done, how to call a tool — and that is where it fails
(observed with Qwen3 1.7B: it announced the work and stopped, or listed a
folder and stopped). Asked one narrow question at a time, with the answer's
shape fixed, the same model does far better. So for "create/write ... in a
folder" requests:

    plan (JSON: folder, files and their purpose, a quick check command)
      -> each file: write its whole content, in a fresh short context that
         holds the files written so far (so imports and names agree)
      -> exact checks (syntax, classic mistakes) -> repair from the error, ≤ 2 times
      -> the user approves each file as a diff -> the check command
      -> debug loop: the model reads the failure (command, output, the files
         involved), states the cause, then edits a file or runs any command;
         check again — until it passes, the same error repeats, or rounds run out

No step sees the chat history, so earlier refusals cannot be copied.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

MAX_FILES = 8
REPAIRS = 2

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "folder": {"type": "string"},
        "files": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_FILES,
            "items": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "purpose": {"type": "string"}},
                "required": ["path", "purpose"],
            },
        },
        "run": {"type": "string"},
    },
    "required": ["folder", "files", "run"],
}

# Asked to make something new in a place: a creating verb plus a path or a file word.
_CREATE = re.compile(
    r"\b(напиши|написати|створи|створити|згенеруй|зроби|зробити|write|create|generate|make|build|implement|scaffold)\w*",
    re.IGNORECASE,
)
_PLACE = re.compile(r"[/~]|\.\w{1,5}\b|файл|тек|папк|каталог|директор|\bfile|\bfolder|\bdirectory", re.IGNORECASE)


def wants_new_files(request: str) -> bool:
    return bool(_CREATE.search(request) and _PLACE.search(request))


@dataclass(frozen=True)
class PlannedFile:
    path: str
    purpose: str


@dataclass(frozen=True)
class Plan:
    folder: str
    files: list[PlannedFile]
    run: str


class GuidedError(RuntimeError):
    pass


async def _complete(client: httpx.AsyncClient, base_url: str, messages: list[dict], max_tokens: int, schema: dict | None = None) -> str:
    payload: dict = {
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if schema:
        payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
    try:
        response = await client.post(f"{base_url}/v1/chat/completions", json=payload)
        if response.status_code != 200:
            raise GuidedError(f"model server answered HTTP {response.status_code}: {response.text[:200]}")
        return response.json()["choices"][0]["message"].get("content") or ""
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
        raise GuidedError(f"no usable answer from the model: {exc}") from exc


async def make_plan(client: httpx.AsyncClient, base_url: str, request: str, home: str, language: str | None) -> Plan:
    reply = f" Write the purposes in {language}." if language else ""
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You plan small software tasks. Given the user's request, answer with: folder — "
                f"the absolute folder to work in (the user's home is {home}); files — the few files to create, "
                "with paths relative to that folder and one sentence on each file's purpose; run — one shell "
                "command that quickly checks the result and exits (for example importing the module or running "
                "tests), never a command that starts a server or waits for input; empty if there is nothing to "
                "check. Rules: the fewest files that do the job; follow the framework's usual layout (Flask "
                "templates go in templates/); list files so that a file comes after the files it imports; if "
                "third-party packages are needed, include requirements.txt." + reply,
            },
            {"role": "user", "content": request},
        ],
        max_tokens=700,
        schema=PLAN_SCHEMA,
    )
    try:
        data = json.loads(text)
    except ValueError:
        raise GuidedError("the plan was not valid JSON") from None
    files = [
        PlannedFile(str(f["path"]).strip(), str(f["purpose"]).strip())
        for f in data.get("files", [])[:MAX_FILES]
        if str(f.get("path", "")).strip()
    ]
    if not files:
        raise GuidedError("the plan has no files")
    return Plan(folder=str(data.get("folder", "")).strip(), files=files, run=str(data.get("run", "")).strip())


def outline(plan: Plan) -> str:
    return "\n".join(f"- {f.path}: {f.purpose}" for f in plan.files)


def strip_fences(text: str, path: str = "") -> str:
    """Keep only the file's content: models wrap it in ``` fences and often put the
    file's name on the first line (seen: "requirements.txt" inside requirements.txt)."""
    match = re.search(r"```[\w+.-]*\n(.*?)```", text, re.DOTALL)
    lines = _undiff((match.group(1) if match else text).strip("\n").splitlines())
    name = path.rsplit("/", 1)[-1]
    # Leading junk: the file's name, separator lines ("====", "----"), blank lines.
    while lines:
        label = lines[0].strip().strip("#/<>!-* ").strip()
        if not lines[0].strip() or _SEPARATOR.match(lines[0]) or (name and (label in (path, name) or label.endswith("/" + name))):
            lines.pop(0)
        else:
            break
    if name == "requirements.txt":
        lines = [line.strip() for line in lines if not line.strip() or line.lstrip().startswith("#") or _is_package(line.strip())]
    return "\n".join(lines) + "\n"


_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")


def _undiff(lines: list[str]) -> list[str]:
    """A file written as a diff (seen after the user pasted Meitapo's own change cards
    into the request: "+10", "−0", "@@ -0,0 +1,10 @@", then every line indented by one
    space) becomes the file it describes: the new side of the hunk."""
    header = next((i for i, line in enumerate(lines[:6]) if _HUNK.match(line)), None)
    if header is None:
        return lines
    body = [line for line in lines[header + 1 :] if not _HUNK.match(line)]
    if not all(not line or line[0] in " +-" for line in body):
        return body  # only the header was copied; the rest is plain content
    return [line[1:] for line in body if not line or line[0] in " +"]


def _is_package(line: str) -> bool:
    """A requirement line that pip can install: looks like one, and does not name a module
    of Python's standard library (seen: "sqlite3", which makes the whole install fail)."""
    if not _REQUIREMENT.match(line):
        return False
    name = re.split(r"[\[<>=!~;\s]", line, maxsplit=1)[0]
    return name.lower().replace("-", "_") not in _STDLIB


_STDLIB = {name.lower() for name in sys.stdlib_module_names}


_SEPARATOR = re.compile(r"^\s*[=\-*#~_`]{3,}\s*$")
_REQUIREMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[\w,\s-]+\])?\s*([<>=!~]=?\s*[\w.*+-]+\s*,?\s*)*(;.*)?$")


WRITTEN_BUDGET = 6000  # characters of already-written files shown to the model


def _written_section(written: dict[str, str]) -> str:
    if not written:
        return ""
    parts, used = [], 0
    for path, content in written.items():
        piece = content if used + len(content) <= WRITTEN_BUDGET else content[: max(0, WRITTEN_BUDGET - used)] + "\n[…]\n"
        used += len(piece)
        parts.append(f"--- {path} ---\n{piece}")
        if used >= WRITTEN_BUDGET:
            break
    return (
        "\nFiles already written — use their names, imports and routes; do not define again what they define:\n"
        + "\n".join(parts)
        + "\n"
    )


async def write_file(
    client: httpx.AsyncClient,
    base_url: str,
    request: str,
    plan: Plan,
    file: PlannedFile,
    written: dict[str, str] | None = None,
) -> str:
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You write one complete source file. Reply with the file's content only, inside one "
                "code block. No explanations, no placeholders, no '...': the file must work as is.",
            },
            {
                "role": "user",
                "content": f"Task: {request}\nAll files of the project:\n{outline(plan)}\n"
                f"{_written_section(written or {})}\n"
                f"Write the complete content of {file.path} ({file.purpose}).",
            },
        ],
        max_tokens=3000,
    )
    return strip_fences(text, file.path)


async def repair_file(client: httpx.AsyncClient, base_url: str, file: PlannedFile, content: str, problem: str) -> str:
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You fix one source file. Reply with the whole corrected file inside one code block, "
                "nothing else.",
            },
            {"role": "user", "content": f"File {file.path}:\n```\n{content}```\nProblem: {problem}\nFix it."},
        ],
        max_tokens=3000,
    )
    return strip_fences(text, file.path)


def problems(path: str, content: str) -> str | None:
    """An exact, model-readable description of what is wrong, or None."""
    if not content.strip():
        return "the file is empty"
    if "..." in content and path.endswith(".py") and re.search(r"^\s*\.\.\.\s*$", content, re.M):
        return "the file contains '...' placeholders instead of code"
    if path.endswith(".py"):
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            return f"syntax error at line {exc.lineno}: {exc.msg}"
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                return f"line {node.lineno}: bare `except:` catches everything; catch specific exceptions"
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for default in node.args.defaults:
                    if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                        return f"line {default.lineno}: mutable default argument in {node.name}(); use None"
    elif path.endswith(".json"):
        try:
            json.loads(content)
        except ValueError as exc:
            return f"invalid JSON: {exc}"
    return None


def target_path(plan: Plan, file: PlannedFile) -> str:
    """Where a planned file goes: its own absolute path, or inside the plan's folder."""
    if file.path.startswith(("/", "~")):
        return file.path
    return f"{(plan.folder or '~').rstrip('/')}/{file.path}"


# -- run and fix ------------------------------------------------------------------------

# Import name -> package name, where they differ.
PACKAGES = {
    "flask_sqlalchemy": "Flask-SQLAlchemy", "yaml": "PyYAML", "cv2": "opencv-python", "PIL": "Pillow",
    "sklearn": "scikit-learn", "bs4": "beautifulsoup4", "dotenv": "python-dotenv", "jwt": "PyJWT",
}  # fmt: skip
VENV_PYTHON = ".venv/bin/python"


@dataclass(frozen=True)
class Diagnosis:
    missing_module: str | None = None  # an import that failed
    file: PlannedFile | None = None  # a written file the traceback points into
    error: str = ""  # the end of the output, for the model


def diagnose(output: str, plan: Plan) -> Diagnosis:
    """What a failed check run says: a missing package, or an error in one of our files."""
    tail = output[-2500:]
    missing = re.search(r"No module named '?([\w.]+)'?", output)  # quoted from imports, bare from `python -m`
    if missing:
        return Diagnosis(missing_module=missing.group(1).split(".")[0], error=tail)
    for path in reversed(re.findall(r'File "([^"]+)", line \d+', output)):  # the innermost frame first
        for file in plan.files:
            if path.endswith("/" + file.path) or path == file.path:
                return Diagnosis(file=file, error=tail)
    return Diagnosis(error=tail)


def setup_command(module: str, has_requirements: bool) -> str:
    install = "-r requirements.txt" if has_requirements else PACKAGES.get(module, module)
    return f"python3 -m venv .venv && {VENV_PYTHON} -m pip install --quiet {install}"


def in_venv(command: str) -> str:
    """Run a python or pip command with the project's .venv (a bare `pip install` would hit
    the system Python, which most distributions refuse to change)."""
    command = re.sub(r"^pip3?\b", f"{VENV_PYTHON} -m pip", command.strip())
    return re.sub(r"^(python3?|python3\.\d+)\b", VENV_PYTHON, command)


# Commands that start something long-running instead of checking and exiting.
_LONG_RUNNING = re.compile(
    r"flask\s+run|\.run\(|runserver|uvicorn|gunicorn|http\.server|npm\s+(run\s+)?(start|dev)|"
    r"--host|--port|\bserve\b|streamlit\s+run",
    re.IGNORECASE,
)


_TEST_RUNNER = re.compile(r"\bpytest\b|\bunittest\b|\btox\b|\bnox\b", re.IGNORECASE)
SMOKE_SCRIPT = Path(__file__).with_name("smoke.py")


def check_command(plan: Plan) -> str:
    """How to check the written files. A Python project gets Meitapo's smoke test, which
    imports every planned module and, for a Flask app, opens the pages and sends the
    forms on a copy of the project (see smoke.py): it exits on its own and finds bugs an
    import cannot. The plan's own command is kept only when it runs tests: anything else
    a small model picks tends to start a server (`flask run`, or `python3 app.py` that
    calls app.run()) and would hang until the timeout."""
    modules = [m for m in (_module_name(f.path) for f in plan.files) if m]
    has_tests = any(re.search(r"(^|/)(test_\w*|\w*_test)\.py$|(^|/)tests?/", f.path) for f in plan.files)
    if has_tests and plan.run and _TEST_RUNNER.search(plan.run) and not _LONG_RUNNING.search(plan.run):
        return plan.run  # seen: "pytest" for a project without tests, and pytest not installed
    if modules:
        return shlex.join(["python3", str(SMOKE_SCRIPT), *modules])
    return plan.run if plan.run and not _LONG_RUNNING.search(plan.run) else ""


def _module_name(path: str) -> str | None:
    """`routes/notes.py` -> `routes.notes`; None for what cannot be imported by name."""
    if not path.endswith(".py") or path.startswith(("/", "~")):
        return None
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) if parts and all(p.isidentifier() for p in parts) else None


@dataclass(frozen=True)
class ServeHint:
    command: str  # run in the project folder
    url: str


_SERVE = re.compile(r"^serve: (flask|asgi) ([\w.]+):(\S+) (main|-)$", re.M)


def serve_hint(output: str, root: Path) -> ServeHint | None:
    """How to start the app the smoke test found, for the user: exact, because small
    models suggest `python3 app.py` for a file that never starts a server."""
    found = _SERVE.search(output)
    if not found:
        return None
    kind, module, app, main = found.groups()
    venv = (root / ".venv" / "bin" / "python").exists()
    python = VENV_PYTHON if venv else "python3"
    source = _read(root / (module.replace(".", "/") + ".py"))
    port = re.search(r"\bport\s*=\s*(\d{2,5})", source) if main == "main" else None
    default = 5000 if kind == "flask" else 8000
    url = f"http://127.0.0.1:{port.group(1) if port else default}"
    if main == "main":
        command = f"{python} -m {module}"
    elif kind == "flask":
        command = f"{python} -m flask --app {module}:{app} run"
    else:
        command = f"{python} -m uvicorn {module}:{app}"
    if kind == "asgi" and venv and not (root / ".venv" / "bin" / "uvicorn").exists() and (main == "-" or "uvicorn" in source):
        command = f"{python} -m pip install --quiet uvicorn && {command}"
    return ServeHint(command=command, url=url)


# -- the debug loop -------------------------------------------------------------------------

FIX_ROUNDS = 4
CONTEXT_BUDGET = 8000  # characters of project files shown when diagnosing

FIX_SCHEMA = {
    "type": "object",
    "properties": {
        "cause": {"type": "string"},
        "action": {"type": "string", "enum": ["edit_file", "create_file", "run_command", "give_up"]},
        "path": {"type": "string"},
        "old": {"type": "string"},
        "new": {"type": "string"},
        "content": {"type": "string"},
        "command": {"type": "string"},
    },
    "required": ["cause", "action", "path", "old", "new", "content", "command"],
}
ACTIONS = ("edit_file", "create_file", "run_command", "give_up")


@dataclass(frozen=True)
class Remedy:
    cause: str
    action: str  # one of ACTIONS
    path: str = ""
    old: str = ""  # edit_file: the lines to replace, copied from the file
    new: str = ""  # edit_file: what replaces them
    content: str = ""  # create_file: the whole new file
    command: str = ""


def error_signature(output: str) -> str:
    """The failure's last meaningful line, numbers blanked: the same error twice means no progress."""
    lines = [line.strip() for line in output.strip().splitlines() if line.strip() and not line.startswith("[notice]")]
    return re.sub(r"\d+", "#", lines[-1]) if lines else ""


def evidence(output: str, files: dict[str, str]) -> str:
    """Project files for the diagnosis: those the output mentions first, then the rest, within budget."""
    named = [p for p in files if p.rsplit("/", 1)[-1] in output]
    order = named + [p for p in files if p not in named]
    parts, used = [], 0
    for path in order:
        content = files[path]
        if used + len(content) > CONTEXT_BUDGET:
            content = content[: max(0, CONTEXT_BUDGET - used)] + "\n[…]\n"
        parts.append(f"--- {path} ---\n{content}")
        used += len(content)
        if used >= CONTEXT_BUDGET:
            break
    return "\n".join(parts)


# -- facts the app establishes exactly ------------------------------------------------------

_SKIP_DIRS = {".venv", "venv", "env", ".git", "node_modules", "__pycache__", "build", "dist"}
MAX_SCANNED = 300  # Python files read to learn the project's modules


def project_modules(root: Path) -> dict[str, tuple[str, frozenset[str]]]:
    """import name -> (path relative to root, top-level names it defines), for the
    project's Python files."""
    found: dict[str, tuple[str, frozenset[str]]] = {}
    for path in sorted(_python_files(root))[:MAX_SCANNED]:
        relative = path.relative_to(root).as_posix()
        name = _module_name(relative)
        if name:
            found[name] = (relative, _defined_names(_read(path)))
    return found


def _python_files(root: Path) -> list[Path]:
    out: list[Path] = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        out += [Path(folder) / n for n in names if n.endswith(".py")]
        if len(out) > MAX_SCANNED:
            break
    return out


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _defined_names(source: str) -> frozenset[str]:
    """What a module defines at the top level (classes, functions, variables)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return frozenset()
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return frozenset(names)


def module_facts(modules: dict[str, tuple[str, frozenset[str]]]) -> str:
    """The project's modules for the model: small models guess `from models import db`
    when db lives in models/review.py."""
    if not modules:
        return ""
    lines = [f"- {name} ({path}): defines {', '.join(sorted(names)[:15]) or 'nothing'}"
             for name, (path, names) in modules.items()]  # fmt: skip
    return (
        "Python modules of the project (import a name from the module that defines it, "
        "e.g. `from package.module import name`):\n" + "\n".join(lines) + "\n"
    )


@dataclass(frozen=True)
class ImportFix:
    path: str  # relative to the project folder
    names: tuple[str, ...]
    wrong: str  # where the code imported them from
    right: tuple[str, ...]  # the modules that define them
    content: str  # the file with the import corrected


_BAD_IMPORT = re.compile(r"cannot import name '(\w+)' from '([\w.]+)'|No module named '([\w.]+)'")


def fix_import(output: str, root: Path) -> ImportFix | None:
    """An import of the project's own code from the wrong module, corrected exactly:
    every imported name is looked up among the project's modules, and the import is
    rewritten when each name is defined in exactly one of them."""
    bad = _BAD_IMPORT.search(output)
    if not bad:
        return None
    modules = project_modules(root)
    missing = bad.group(3)
    if missing and missing.split(".")[0] not in {m.split(".")[0] for m in modules}:
        return None  # a third-party package, not our code
    frame = _project_frame(output, root)
    if frame is None:
        return None
    path, number = frame
    source = _read(root / path)
    lines = source.splitlines(keepends=True)
    if not 0 < number <= len(lines):
        return None
    line = lines[number - 1]
    try:
        statement = ast.parse(line.strip()).body[0]
    except (SyntaxError, IndexError):
        return None
    if not isinstance(statement, ast.ImportFrom) or statement.level or not statement.module:
        return None
    this = _module_name(path)
    groups: dict[str, list[str]] = {}
    for alias in statement.names:
        owners = [m for m, (_, names) in modules.items() if alias.name in names and m != this]
        if len(owners) != 1 or owners[0] == statement.module:
            return None  # unknown, ambiguous, or already right (the failure is elsewhere)
        groups.setdefault(owners[0], []).append(alias.name + (f" as {alias.asname}" if alias.asname else ""))
    indent = line[: len(line) - len(line.lstrip())]
    imports = [f"{indent}from {module} import {', '.join(names)}" for module, names in groups.items()]
    lines[number - 1] = "\n".join(imports) + ("\n" if line.endswith("\n") else "")
    return ImportFix(
        path=path,
        names=tuple(a.name for a in statement.names),
        wrong=statement.module,
        right=tuple(groups),
        content="".join(lines),
    )


def _project_frame(output: str, root: Path) -> tuple[str, int] | None:
    """The innermost traceback frame in the project's own files: (relative path, line)."""
    base = str(root.resolve()) + os.sep
    for path, number in reversed(re.findall(r'File "([^"]+)", line (\d+)', output)):
        if path.startswith(base):
            return path[len(base) :], int(number)
    return None


def apply_edit(current: str, old: str, new: str) -> str | None:
    """Replace `old` with `new` in a file: exactly, or else line by line ignoring
    indentation and trailing spaces (small models re-indent what they copy). None if
    `old` is not found exactly once."""
    if old and current.count(old) == 1:
        return current.replace(old, new)
    wanted = [line.strip() for line in old.strip("\n").splitlines()]
    if not wanted or not any(wanted):
        return None
    lines = current.splitlines(keepends=True)
    stripped = [line.strip() for line in lines]
    starts = [i for i in range(len(lines) - len(wanted) + 1) if stripped[i : i + len(wanted)] == wanted]
    if len(starts) != 1:
        return None
    start = starts[0]
    replacement = new if new.endswith("\n") or not new else new + "\n"
    return "".join(lines[:start]) + replacement + "".join(lines[start + len(wanted) :])


async def think_fix(
    client: httpx.AsyncClient,
    base_url: str,
    request: str,
    command: str,
    output: str,
    files: dict[str, str],
    language: str | None,
    facts: str = "",
) -> Remedy:
    """Ask the model to explain the failure and choose one action. `cause` comes first in
    the answer on purpose: the model has to work out the problem before picking a fix.
    An edit is a replacement of a few lines, not the whole file: rewriting a file, a small
    model drops working code (seen: an import fix that also deleted the model class)."""
    reply = f" Write `cause` in {language}." if language else ""
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You debug a small project. A command failed. First write `cause`: what went "
                "wrong and why, in one or two sentences. Then pick ONE action: edit_file (path relative to the "
                "project folder; `old`: the exact lines to change, copied from the file; `new`: the lines that "
                "replace them; change only what the error needs), create_file (path and the complete `content` "
                "of a file that does not exist yet), run_command (any bash command run in the project folder, "
                "e.g. installing a package), or give_up if it cannot be fixed from here. Leave unused fields "
                "empty. Use only real package names. The project's .venv, if it exists, is "
                "used for the next check automatically. 'Smoke test:' lines come from a test that opened the "
                "app's pages and sent its forms: fix the project's files, not the test." + reply,
            },
            {
                "role": "user",
                "content": f"Task: {request}\nCommand: {command}\nOutput:\n{output[-3000:]}\n\n{facts}"
                f"Project files:\n{evidence(f'{command} {output}', files)}",
            },
        ],
        max_tokens=3000,
        schema=FIX_SCHEMA,
    )
    try:
        data = json.loads(text)
    except ValueError:
        raise GuidedError("the diagnosis was not valid JSON") from None
    action = data.get("action") if data.get("action") in ACTIONS else "give_up"
    return Remedy(
        cause=str(data.get("cause", "")).strip(),
        action=action,
        path=str(data.get("path", "")).strip(),
        old=str(data.get("old", "")),
        new=str(data.get("new", "")),
        content=str(data.get("content", "")),
        command=str(data.get("command", "")).strip(),
    )
