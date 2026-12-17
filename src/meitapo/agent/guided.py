"""Guided file tasks: the app leads, the model fills in one small piece at a time.

In a free tool loop a small model has to decide everything itself — what
next, when it is done, how to call a tool — and that is where it fails
(observed with Qwen3 1.7B: it announced the work and stopped, or listed a
folder and stopped). Asked one narrow question at a time, with the answer's
shape fixed, the same model does far better. So for "create/write ... in a
folder" requests:

    plan (JSON: folder, files and their purpose, how the user starts it, what it is)
      -> each file: write its whole content, in a fresh short context that
         holds the files written so far (so imports and names agree)
      -> exact checks (syntax, classic mistakes) -> repair from the error, ≤ 2 times
      -> the user approves each file as a diff
      -> check, the same way for every language (app/chat/ drives it): install
         the dependencies and run the static check of its toolchain
         (agent/toolchains.py), then a trial run that starts the program as its
         user would and uses it (agent/trial.py)
      -> debug loop: exact fixes first (a missing package, a wrong import), else
         the model reads the failure with facts about the project (agent/facts.py),
         states the cause, then edits a few lines, creates a file, runs a command
         or changes the start command — until it works, the same error repeats,
         or rounds run out

No step sees the chat history, so earlier refusals cannot be copied.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shlex
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

import httpx

from meitapo import redact, tomodel
from meitapo.agent import facts, structured
from meitapo.agent.toolchains import Toolchain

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
        "start": {"type": "string"},
        "kind": {"type": "string", "enum": ["server", "program", "library"]},
    },
    "required": ["folder", "files", "start", "kind"],
}

# Asked to make something new in a place: a creating verb plus a path or a file word.
_CREATE = re.compile(
    r"\b(напиши|написати|створи|створити|згенеруй|зроби|зробити|write|create|generate|make|build|implement|scaffold)\w*",
    re.IGNORECASE,
)
_PLACE = re.compile(r"[/~]|\.\w{1,5}\b|файл|тек|папк|каталог|директор|\bfile|\bfolder|\bdirectory", re.IGNORECASE)


# Asked to repair what exists: then it is never a new project, whatever verbs it has
# ("make test fails" has "make" and a folder).
_REPAIR = re.compile(
    r"виправ|полагод|відремонт|не працю|не проход|не компіл|не запуска|не збира|помилк|падає|зламал"
    r"|\b(?:fix|repair|debug|broken|fails?|failing|failed|errors?|crash\w*|bug\w*|doesn't work|does not work)\b",
    re.IGNORECASE,
)
# A path from its start: not the rest of a URL (`https://x/y`) or of a relative path (`src/a.py`).
_PATH = re.compile(r"(?<![\w:/.~-])(?:~|/)[^\s'\"`,;:()]*[^\s'\"`,;:().!?]")


def wants_new_files(request: str) -> bool:
    """A request to create something new, from its words alone. The caller also checks
    the disk: a request that names an existing folder of code is about that code. Repair
    words anywhere rule it out: building a new project unasked is worse than not."""
    return bool(_CREATE.search(request) and _PLACE.search(request) and not _REPAIR.search(request))


def names_place(request: str) -> bool:
    """The request says where: a path, a file name, or a folder word."""
    return bool(_PLACE.search(request))


def wants_repair(request: str) -> bool:
    """The request asks to fix something that does not work: said in its instruction
    (see `_instruction`), not in what it describes."""
    return bool(_REPAIR.search(_instruction(request)))


INSTRUCTION_ENDS = 300  # characters at each end of a long request where its instruction is


def _instruction(request: str) -> str:
    """Where a request says what the user wants: all of a short one; the opening and the
    closing of a long one (a specification, pasted code or a log), where people put
    "fix this" or "build this". The middle describes the thing: a specification's
    "errors" and "if it fails" are requirements, not a broken program (seen: a project
    spec was taken for a repair and the model was pushed to "run and fix" nothing)."""
    if len(request) <= 2 * INSTRUCTION_ENDS:
        return request
    return f"{request[:INSTRUCTION_ENDS]}\n{request[-INSTRUCTION_ENDS:]}"


def named_paths(request: str) -> list[str]:
    """Paths the request names (`~/x/y`, `/x/y`), in order."""
    return list(dict.fromkeys(m.group(0) for m in _PATH.finditer(request)))


_FILE_NAME = re.compile(r"\.\w{1,5}$")


def named_folder(request: str) -> str | None:
    """The one folder the request names: a path, or the folder of a named file. None when
    it names none or several (then which one is the model's reading)."""
    folders = {
        (path.rsplit("/", 1)[0] or "/" if _FILE_NAME.search(path) else path).rstrip("/") or "/"
        for path in named_paths(request)
    }
    return folders.pop() if len(folders) == 1 else None


def settle_folder(plan: Plan, request: str, home: str) -> Plan:
    """The plan's folder as the user named it: a small model put the work in the home
    folder while the request named another (seen: Qwen3 1.7B, `~/wc.py` for "in
    ~/x/py-new-wc"). A folder inside the named one is the plan's choice and kept."""
    named = named_folder(request)
    if named is None:
        return plan
    planned, wanted = _expand(plan.folder or "~", home), _expand(named, home)
    if planned == wanted or planned.startswith(wanted.rstrip("/") + "/"):
        return plan
    return replace(plan, folder=named)


def _expand(path: str, home: str) -> str:
    return (home.rstrip("/") + path[1:] if path.startswith("~") else path).rstrip("/") or "/"


@dataclass(frozen=True)
class PlannedFile:
    path: str
    purpose: str


@dataclass(frozen=True)
class Plan:
    folder: str
    files: list[PlannedFile]
    start: str = ""  # how the user starts the finished program
    kind: str = "program"  # server (web app or API), program, or library (nothing to run)


class GuidedError(RuntimeError):
    pass


async def _complete(
    client: httpx.AsyncClient, base_url: str, messages: list[dict], max_tokens: int, schema: dict | None = None,
    usable: Callable[[str], bool] | None = None, go_on: bool = False,
) -> str:  # fmt: skip
    try:
        return await structured.ask_json(client, base_url, messages, max_tokens, schema, usable=usable, go_on=go_on)
    except structured.StructuredError as exc:
        raise GuidedError(str(exc)) from exc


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
                "with paths relative to that folder and one sentence on each file's purpose; start — the shell "
                "command the user runs in that folder to start the finished program (for a web app or API, the "
                "command that starts its server); empty for a library; kind — server (a web app or API), "
                "program (runs and exits, or reads input) or library. Rules: the fewest files that do the job; "
                "follow the usual layout of the language and framework; list files so that a file comes after "
                "the files it imports; if third-party packages are needed, include the dependency list "
                "(requirements.txt, package.json, …)." + reply,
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
    kind = data.get("kind") if data.get("kind") in ("server", "program", "library") else "program"
    return Plan(folder=str(data.get("folder", "")).strip(), files=files, start=str(data.get("start", "")).strip(), kind=kind)


VERIFY_SCHEMA = {
    "type": "object",
    "properties": {"start": {"type": "string"}, "kind": {"type": "string", "enum": ["server", "program", "library"]}},
    "required": ["start", "kind"],
}


REPRO_SCHEMA = {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}


async def repro_command(client: httpx.AsyncClient, base_url: str, request: str, folder: str, listing: list[str]) -> str:
    """For a repair request: the shell command that shows the problem, run in the folder
    (the one the request names, if it names one). "" when there is none to run."""
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "The user reports a problem with a project. Answer with command: the shell command, "
                "run in the project folder, that shows the problem (the command or script the user names, if "
                "any; otherwise the project's test or start command). Empty if nothing can be run.",
            },
            {"role": "user", "content": f"Request: {request}\nProject folder: {folder}\nIts files:\n" + "\n".join(listing[:80])},
        ],
        max_tokens=100,
        schema=REPRO_SCHEMA,
    )
    try:
        data = json.loads(text)
    except ValueError:
        raise GuidedError("the answer was not valid JSON") from None
    return check_command(str(data.get("command", "")) if isinstance(data, dict) else "", folder)


# A pipe into a filter that only trims the output: the pipeline's status is the filter's,
# so a failing check would look like a pass. The app keeps the last lines itself.
_TRIM_PIPE = re.compile(r"\s*\|\s*(?:head|tail)(?:\s+-{1,2}[\w=-]+(?:\s+\d+)?)*\s*$")
_CD_PREFIX = re.compile(r"^\s*cd\s+(\S+)\s*&&\s*")


def check_command(command: str, folder: str) -> str:
    """A command the app runs as a check, so that its exit status is the check's: without
    pipes into head or tail (Qwen3.5 2B named `python check.py 2>&1 | head -100`, whose
    status 0 read as a pass), and without a `cd` into the folder it already runs in."""
    command = command.strip()
    while (trimmed := _TRIM_PIPE.sub("", command)) != command:
        command = trimmed
    match = _CD_PREFIX.match(command)
    if match and match.group(1).rstrip("/") == folder.rstrip("/"):
        command = command[match.end():]
    return command.strip()


WAITS_SCHEMA = {
    "type": "object",
    "properties": {
        "waits": {"type": "boolean"},
        "goes_on": {"type": "boolean"},
        "options": {"type": "array", "maxItems": 4, "items": {"type": "string"}},
    },
    "required": ["waits", "goes_on", "options"],
}
WAITS_CHARS = 1500  # of the request and of the reply, from their ends


@dataclass(frozen=True)
class Waiting:
    waits: bool
    options: tuple[str, ...] = ()
    goes_on: bool = False  # it says it is going on with the work itself (and called nothing)


def may_ask(reply: str) -> bool:
    """Words that might wait for the user: they contain a question mark (any script's)."""
    return any(mark in reply for mark in "?？؟")


async def read_reply(client: httpx.AsyncClient, base_url: str, request: str, reply: str) -> Waiting:
    """What a reply in words that ends a step does: waits on a question (information or a
    choice only the user can give), not a finished answer that offers more help, with up
    to four short answers to offer as buttons; or goes on, saying what the model is doing
    or about to do itself ("I am writing the services now… Continuing."), with no tool
    called, so nothing is being done. A small separate request: a model that asks in
    words instead of calling ask_user is still asking, and one that announces its next
    steps has stopped (Gemma 4 12B did so three times in a row on a long build)."""
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You read an assistant's reply to a user's request. waits: true if the reply asks "
                "for information or a decision that only the user can give, and the task cannot go on without "
                "it; false if the reply answers or finishes the request (a closing offer such as \"want me to "
                "show more?\" is not waiting). goes_on: true if the reply says the assistant is going on with "
                "the work itself, now or next (it announces steps it is taking, files it is writing, that it "
                "continues), instead of finishing or asking; false if it finished, asks, or only offers more "
                "help. options: when waits, up to four short answers the user could pick, in the reply's "
                "language; otherwise empty.",
            },
            {"role": "user", "content": f"Request:\n{request[-WAITS_CHARS:]}\n\nReply:\n{reply[-WAITS_CHARS:]}"},
        ],
        max_tokens=200,
        schema=WAITS_SCHEMA,
    )
    try:
        data = json.loads(text)
    except ValueError:
        raise GuidedError("the answer was not valid JSON") from None
    if not isinstance(data, dict) or not isinstance(data.get("waits"), bool):
        raise GuidedError("the answer did not say whether the reply waits")
    if data["waits"] and not may_ask(reply):
        # Words with no question mark ask nothing: a small judge takes "Let us open the file
        # for editing." for waiting (Qwen3 1.7B), and the task stopped as a question. They
        # stopped the work instead: sent back as announced work, a real need for the user is
        # asked with ask_user.
        return Waiting(False, (), True)
    options = data["options"] if data["waits"] and isinstance(data.get("options"), list) else []
    goes_on = data.get("goes_on") is True and not data["waits"]
    return Waiting(data["waits"], tuple(str(o).strip() for o in options if str(o).strip())[:4], goes_on)


async def verify_plan(
    client: httpx.AsyncClient, base_url: str, request: str, folder: str, listing: list[str], changed: list[str]
) -> Plan:
    """For checking an existing project after the model changed it: how it is started and
    what it is, from its files (the trial run then shows if the guess was right, and the
    debug loop can change the start command)."""
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You tell how to check that a project does what the request asks. Answer with "
                "start — the shell command, run in the project folder, that shows it: the test or command the "
                "request names, if it names one; otherwise the command a user runs to start the program (for "
                "a web app or API, the one that starts its server; empty if there is nothing to run, e.g. a "
                "library) — and kind: server (a web app or API), program (runs and exits, or reads input) or "
                "library.",
            },
            {
                "role": "user",
                "content": f"Request: {request}\nProject folder: {folder}\nIts files:\n"
                + "\n".join(listing[:80])
                + f"\nJust changed: {', '.join(changed)}",
            },
        ],
        max_tokens=200,
        schema=VERIFY_SCHEMA,
    )
    try:
        data = json.loads(text)
    except ValueError:
        raise GuidedError("the answer was not valid JSON") from None
    kind = data.get("kind") if data.get("kind") in ("server", "program", "library") else "program"
    return Plan(
        folder=folder,
        files=[PlannedFile(path, "") for path in changed],
        start=str(data.get("start", "")).strip(),
        kind=kind,
    )


def outline(plan: Plan) -> str:
    return "\n".join(f"- {f.path}: {f.purpose}" for f in plan.files)


_FENCED = re.compile(r"```[\w+.-]*\n(.*?)```", re.DOTALL)


def strip_fences(text: str, path: str = "") -> str:
    """Keep only the file's content: models wrap it in ``` fences and often put the
    file's name on the first line (seen: "requirements.txt" inside requirements.txt)."""
    match = _FENCED.search(text)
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
        max_tokens=3000,  # a request's share: a longer file goes on (structured.ask_json)
        usable=_has_block,
        go_on=True,
    )
    return strip_fences(text, file.path)


def _has_block(text: str) -> bool:
    """Whether an answer holds one whole fenced file. Asked for one file, Gemma 4 12B wrote
    the whole project, a block per file, past the limit; the first block was the file."""
    return _FENCED.search(text) is not None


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
        go_on=True,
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


# -- how to check -----------------------------------------------------------------------------

# Commands that open a window or a browser instead of running the program.
_OPENER = re.compile(r"^\s*(xdg-open|open|start|explorer|firefox|chromium|google-chrome|sensible-browser)\b")


def start_command(plan: Plan, chain: Toolchain | None) -> str:
    """How to start the program for a trial: the plan's command, or the toolchain's when
    the plan has none, it would only open a browser (`open index.html`), or it runs a text
    document (`python3 hello.txt`: a plan of text files has no program to start)."""
    if plan.start and not _OPENER.search(plan.start) and not _runs_a_document(plan.start):
        return plan.start
    return chain.start if chain is not None else ""


def _runs_a_document(command: str) -> bool:
    """Whether a command names a text document among its words. Qwen3 1.7B asked for a text
    file, planned it as a program run with Python, and the check failed on it; the model was
    then sent to debug it and rewrote the file as code."""
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    return any(Path(word).suffix.lower() in facts.DOCUMENT_SUFFIXES for word in words)


# What may stand before a command that then runs the same thing in another setting: variables, a virtual
# environment's activation, a move to a folder, the interpreter asked to run it as a module.
_SETTING = re.compile(
    r"\s*(?P<variable>(?:export\s+)?[A-Za-z_]\w*=(?:\"[^\"]*\"|'[^']*'|[^\s;&|\"'`()]*)(?=[\s;&])\s*(?:&&|;)?)"
    r"|\s*(?P<activation>(?:source|\.)\s+[^\s;&|]*activate\s*(?:&&|;))"
    r"|\s*(?P<move>cd\s+(?P<folder>\"[^\"]*\"|'[^']*'|[^\s;&|]+)\s*(?:&&|;))"
    r"|\s*(?P<module>(?:[^\s;&|]*/)?python[\d.]*\s+-m(?=\s))"
)


def in_another_setting(command: str, failed: str, root: Path) -> str:
    """`command` when it runs what failed again with only a setting put before it (`export PYTHONPATH=. && …`):
    that is then how the check runs, as run on its own it would fix nothing for the next check. Returned as a
    trial runs it, in a copy of `root`: a move to the project's folder and an activation are left out (the trial
    starts there, with the project's tools on PATH). "" when it is some other command."""
    command, failed = command.strip(), failed.strip()
    if not failed or command == failed or not command.endswith(failed):
        return ""
    before = command[: -len(failed)]
    if not before[-1].isspace():
        return ""  # the end of another word
    kept: list[str] = []
    at = 0
    while before[at:].strip():
        found = _SETTING.match(before, at)
        if found is None:
            return ""
        at = found.end()
        if found["move"]:
            if (root / os.path.expanduser(found["folder"].strip("\"'"))).resolve() != root.resolve():
                return ""
        elif not found["activation"]:
            kept.append(found[0].strip().replace(str(root), "."))
    return " ".join([*kept, failed])


def program_kind(plan: Plan, chain: Toolchain | None) -> str:
    return chain.kind if chain is not None and chain.kind else plan.kind


def library_modules(paths: Iterable[str]) -> list[str]:
    """The import names of a library's own Python modules, not its tests: what a user of
    it would import."""
    names = {_module_name(path) for path in paths}
    return sorted(
        name for name in names
        if name and not any(part.startswith("test") or part == "conftest" for part in name.split("."))
    )  # fmt: skip


USAGE_SCHEMA = {"type": "object", "properties": {"script": {"type": "string"}}, "required": ["script"]}


async def usage_script(
    client: httpx.AsyncClient, base_url: str, request: str, done_when: tuple[str, ...], written: dict[str, str],
    path: str, command: str,
) -> str:  # fmt: skip
    """A short script that uses the finished library as its user would, from the request:
    loading a library runs none of its functions (deskflow-mini, Qwen3.5 9B: a method
    called `tzinfo.utcnanoseconds()`, which does not exist; it imported fine and failed
    every rule). It finds code that crashes, not wrong values: the model that wrote the
    library misreads the request the same way in a check (the same run's script asserted
    1 credit for a room the request prices double; the library was right). Empty if the
    model wrote none."""
    contract = "".join(f"\n{n}. {item}" for n, item in enumerate(done_when, 1))
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You check a finished library by using it as its user would. Answer with `script`: "
                "one short, complete script that imports the library by the names the request gives and calls "
                "each thing the request asks for at least once, with inputs the request allows, printing what "
                "each call returns. Where the request says a call raises an error, catch that error and print "
                "it; let every other error stop the script. No assert: this finds code that crashes, not wrong "
                "values. No input, no network, no files outside the project; it ends within seconds.",
            },
            {
                "role": "user",
                "content": f"Task: {request}\n"
                + (f"It is done when:{contract}\n" if contract else "")
                + f"{_written_section(written)}\n"
                f"Write {path}, run as `{command}` in the project folder.",
            },
        ],
        max_tokens=3000,
        schema=USAGE_SCHEMA,
    )
    try:
        script = json.loads(text).get("script", "")
    except (ValueError, AttributeError):
        raise GuidedError("the usage script was not valid JSON") from None
    return strip_fences(str(script), path) if str(script).strip() else ""


def _module_name(path: str) -> str | None:
    """`routes/notes.py` -> `routes.notes`; None for what cannot be imported by name."""
    if not path.endswith(".py") or path.startswith(("/", "~")):
        return None
    parts = path[:-3].split("/")
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) if parts and all(p.isidentifier() for p in parts) else None


# -- the debug loop -------------------------------------------------------------------------

FIX_ROUNDS = 4
MAX_INSTALL_ROUNDS = 6  # rounds an install gives back: it is no attempt at the fault, and a project lacks few packages
CONTEXT_BUDGET = 8000  # characters of project files shown when diagnosing, at least
CONTEXT_MOST = 24_000  # and at most, when the model's context has the room

FIX_SCHEMA = {
    "type": "object",
    "properties": {
        "cause": {"type": "string"},
        "action": {"type": "string", "enum": ["edit_file", "create_file", "run_command", "change_start", "give_up"]},
        "path": {"type": "string"},
        "old": {"type": "string"},
        "new": {"type": "string"},
        "content": {"type": "string"},
        "command": {"type": "string"},
    },
    "required": ["cause", "action", "path", "old", "new", "content", "command"],
}
ACTIONS = ("edit_file", "create_file", "run_command", "change_start", "give_up")


@dataclass(frozen=True)
class Remedy:
    cause: str
    action: str  # one of ACTIONS
    path: str = ""
    old: str = ""  # edit_file: the lines to replace, copied from the file
    new: str = ""  # edit_file: what replaces them
    content: str = ""  # create_file: the whole new file
    command: str = ""  # run_command: any command; change_start: the new start command


def error_signature(output: str) -> str:
    """The failure's last meaningful line, numbers blanked: the same error twice means no progress."""
    lines = [line.strip() for line in output.strip().splitlines() if line.strip() and not line.startswith("[notice]")]
    return re.sub(r"\d+", "#", lines[-1]) if lines else ""


def evidence(files: dict[str, str], budget: int = CONTEXT_BUDGET) -> str:
    """Project files for the diagnosis, in the order given, within `budget` characters. A file that does not
    fit is cut between lines and said to be cut: a model shown half a line took the file for broken."""
    parts, used = [], 0
    for path, content in files.items():
        if used + len(content) > budget:
            kept = content[: max(0, budget - used)]
            kept = kept[: kept.rfind("\n") + 1]
            left = len(content[len(kept) :].splitlines())
            content = f"{kept}[… the file goes on: {left} more lines are not shown]\n"
        parts.append(f"--- {path} ---\n{content}")
        used += len(content)
        if used >= budget:
            break
    return "\n".join(parts)


# -- an exact fix for Python imports ---------------------------------------------------------
# An accelerator on top of the general path (facts.definitions tells the model the same in
# any language): for Python, the corrected import is certain, so Meitapo writes it itself.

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
    if missing and missing.split(".")[0] not in {part for m in modules for part in m.split(".")}:
        return None  # a third-party package, not our code (`models` may be shop/models.py)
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
    if not isinstance(statement, ast.ImportFrom) or not statement.module:
        return None
    this = _module_name(path)
    # `from .models import X` in a package: its absolute name, and written back relative.
    base = _package_of(this, path, statement.level)
    if base is None:
        return None
    wrong = f"{base}.{statement.module}" if base else statement.module
    groups: dict[str, list[str]] = {}
    owner_of: dict[str, str] = {}
    for alias in statement.names:
        owners = [m for m, (_, names) in modules.items() if alias.name in names and m != this]
        if len(owners) != 1:
            return None  # unknown or ambiguous: left to the model
        owner_of[alias.name] = owners[0]
        groups.setdefault(owners[0], []).append(alias.name + (f" as {alias.asname}" if alias.asname else ""))
    if list(groups) == [wrong] or owner_of.get(bad.group(1) or "") == wrong:
        return None  # already right: the failure is elsewhere
    indent = line[: len(line) - len(line.lstrip())]
    imports = [
        f"{indent}from {_written(module, base, statement.level)} import {', '.join(names)}"
        for module, names in groups.items()
    ]  # fmt: skip
    lines[number - 1] = "\n".join(imports) + ("\n" if line.endswith("\n") else "")
    return ImportFix(
        path=path,
        names=tuple(a.name for a in statement.names),
        wrong="." * statement.level + statement.module,
        right=tuple(_written(module, base, statement.level) for module in groups),
        content="".join(lines),
    )


def _package_of(this: str | None, path: str, level: int) -> str | None:
    """The package a relative import starts from (`level` dots in the module `this`, at
    `path`); "" for an absolute import; None when it reaches above the project."""
    if not level:
        return ""
    if this is None:
        return None
    parts = this.split(".") if path.endswith("__init__.py") else this.split(".")[:-1]
    if level - 1 >= len(parts):
        return None
    return ".".join(parts[: len(parts) - (level - 1)])


def _written(module: str, base: str, level: int) -> str:
    """How an import of `module` is written: relative to `base` when the line was relative
    and the module is inside it, else absolute."""
    if level and module.startswith(base + "."):
        return "." * level + module[len(base) + 1 :]
    return module


# A line that checks a result (Python/Node/Rust/C `assert…`, Jest/Chai `expect(…)`).
_CHECK_LINE = re.compile(r"\bassert|\bexpect\s*\(", re.I)
# Where a failure points: Python's `File "p", line N`, and `p:N` as most tools print it.
_LOCATIONS = (re.compile(r'File "([^"]+)", line (\d+)'), re.compile(r"((?:[~\w.\\/-]+/)?[\w.-]+\.\w+):(\d+)"))


def failed_checks(output: str, root: Path) -> dict[str, list[str]]:
    """The check lines a failure points at, by project file: {relative path: [line text]}.
    A fix that changes one of them makes the check pass without fixing anything (Qwen3
    1.7B "fixed" `assert average([2, 4, 6]) == 4` by writing `== 4.0`, then the message)."""
    base = root.resolve()
    found: dict[str, list[str]] = {}
    for pattern in _LOCATIONS:
        for raw, number in pattern.findall(output):
            path = Path(raw)
            path = path if path.is_absolute() else base / path
            try:
                relative = path.resolve().relative_to(base).as_posix()
            except (ValueError, OSError):
                continue
            lines = _read(base / relative).splitlines()
            line = lines[int(number) - 1].strip() if 0 < int(number) <= len(lines) else ""
            if _CHECK_LINE.search(line) and line not in found.setdefault(relative, []):
                found[relative].append(line)
    return {path: lines for path, lines in found.items() if lines}


def changed_check(relative: str, content: str, checks: dict[str, list[str]]) -> str | None:
    """The failed check line that new content for a file no longer has, or None."""
    kept = {line.strip() for line in content.splitlines()}
    return next((line for line in checks.get(relative, []) if line not in kept), None)


def _project_frame(output: str, root: Path) -> tuple[str, int] | None:
    """The innermost traceback frame in the project's own files: (relative path, line)."""
    base = str(root.resolve()) + os.sep
    for path, number in reversed(re.findall(r'File "([^"]+)", line (\d+)', output)):
        if path.startswith(base):
            return path[len(base) :], int(number)
    return None


def _around_secret(current: str, old: str, new: str) -> str | None:
    """The model was shown `[hidden: password]` where the file holds a secret, and wrote it into `old` and `new`: the
    edit with the file's own secrets in their places (`redact.put_back`). Lines copied inexactly are not found so; then
    the text before the stand-in is changed, when what follows it is the same in both. The secret stays where it is:
    the model never sees it, and the stand-in is never written. None when neither works."""
    if (real := redact.put_back(current, tomodel.current().shown(current)[0], old, new)) is not None:
        return current.replace(*real, 1)
    found_old, found_new = redact.STAND_IN.search(old), redact.STAND_IN.search(new)
    if found_old is None or found_new is None or old[found_old.end() :] != new[found_new.end() :]:
        return None
    before_old, before_new = old[: found_old.start()], new[: found_new.start()]
    if not before_old.strip() or before_old == before_new:
        return None
    return apply_edit(current, before_old, before_new)


def apply_edit(current: str, old: str, new: str) -> str | None:
    """Replace `old` with `new` in a file: exactly, or else line by line ignoring
    indentation and trailing spaces (small models re-indent what they copy). None if
    `old` is not found exactly once."""
    if redact.STAND_IN.search(old) or redact.STAND_IN.search(new):
        return _around_secret(current, old, new)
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


FAILURE_CHARS = 3000  # of a failure's output in the request for a fix


async def think_fix(
    client: httpx.AsyncClient,
    base_url: str,
    request: str,
    command: str,
    output: str,  # at most FAILURE_CHARS of it (facts.end_of)
    files: dict[str, str],
    language: str | None,
    facts: str = "",
    tried: tuple[str, ...] = (),  # earlier attempts in this check and how they ended
    budget: int = CONTEXT_BUDGET,  # characters of `files` the model is shown, the most telling first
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
                "content": "You debug a small project. A step of its check failed: installing, a static "
                "check, or a trial run that starts the program with its start command and uses it like its "
                "user would (opens pages, follows links, sends forms). First write `cause`: what went wrong "
                "and why, in one or two sentences. Then pick ONE action: edit_file (path relative to the "
                "project folder; `old`: the exact lines to change, copied from the file; `new`: the lines "
                "that replace them; change only what the error needs), create_file (path and the complete "
                "`content` of a file that does not exist yet), run_command (any shell command, run in the "
                "project folder), change_start (`command`: the right command to start the program, when the "
                "start command itself is wrong), or give_up if it cannot be fixed from here. Leave unused "
                "fields empty. Use only real package names. When a test or check fails, fix the code it "
                "tests, never the test itself." + reply,
            },
            {
                "role": "user",
                "content": f"Task: {request}\nCommand: {command}\nOutput:\n{output}\n\n{facts}"
                + (
                    "Already tried in this check (do not repeat these):\n" + "\n".join(f"- {t}" for t in tried) + "\n\n"
                    if tried
                    else ""
                )
                + f"Project files:\n{evidence(files, budget)}",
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
