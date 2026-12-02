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
      -> run-and-fix: a missing package -> set up .venv and install it;
         a traceback in a written file -> repair that file; then run again

No step sees the chat history, so earlier refusals cannot be copied.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass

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
    body = (match.group(1) if match else text).strip("\n")
    first, _, rest = body.partition("\n")
    name = path.rsplit("/", 1)[-1]
    label = first.strip().strip("#/<>!-* ").strip()
    if name and (label == path or label == name or label.endswith("/" + name)):
        body = rest.lstrip("\n")
    return body + "\n"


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
    """Run a python command with the project's .venv interpreter."""
    return re.sub(r"^(python3?|python3\.\d+)\b", VENV_PYTHON, command.strip())


# Commands that start something long-running instead of checking and exiting.
_LONG_RUNNING = re.compile(
    r"flask\s+run|\.run\(|runserver|uvicorn|gunicorn|http\.server|npm\s+(run\s+)?(start|dev)|"
    r"--host|--port|\bserve\b|streamlit\s+run",
    re.IGNORECASE,
)


def check_command(plan: Plan) -> str:
    """The plan's check, unless it would start a server (small models pick `flask run`
    even when told not to): then import every planned Python module instead, which
    exits at once and still catches missing packages and errors at import time."""
    if plan.run and not _LONG_RUNNING.search(plan.run):
        return plan.run
    modules = [
        f.path[:-3].replace("/", ".") for f in plan.files if f.path.endswith(".py") and not f.path.startswith(("/", "~"))
    ]
    if not modules:
        return ""
    names = ", ".join(repr(m) for m in modules)
    return f'python3 -c "import importlib, sys; sys.path.insert(0, \'.\'); [importlib.import_module(m) for m in ({names},)]; print(\'ok\')"'
