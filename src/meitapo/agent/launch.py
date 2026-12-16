"""How a project is started as a server, found by the app so the user does not type it (decision 103).

What the project declares comes first (`declared`): a Procfile's web process, package.json's `start` or `dev`
script, a Dockerfile's ENTRYPOINT and CMD, a Makefile's run target. These are ways of declaring a start
command, not frameworks. A project that declares none is read by the model (`guess`), from its file list, the
commands in its notes, its manifests and the heads of its entry files.

Every command found is only offered: the user sees it and presses "start" (app/preview.py).

Only files inside the project are read: never one that starts with a dot, looks like a secret, or is a link
that leads out.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import httpx

from meitapo.agent import structured
from meitapo.secretfiles import is_secret

COMMAND_LENGTH = 1000
MAKE_TARGETS = ("run", "start", "serve", "dev")
ENTRY_NAMES = ("main", "app", "server", "index", "manage", "wsgi", "asgi", "run")
MANIFESTS = ("requirements.txt", "package.json", "pyproject.toml", "Cargo.toml", "go.mod", "Gemfile", "composer.json", "deno.json")
_SKIP_FOLDERS = {"node_modules", "__pycache__", "venv", "dist", "build", "target", "vendor"}
_DEPTH = 3
_LISTED = 150  # file names the model is shown
_WALKED = 2000  # names looked at, at most
_PART = 1500  # characters of one file the model is shown, at most
_ENTRIES = 6  # entry files shown, at most

ANSWER_TOKENS = 200
SCHEMA = {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}
_SYSTEM_BINS = ("/usr/local/sbin/", "/usr/local/bin/", "/usr/sbin/", "/usr/bin/", "/sbin/", "/bin/")
SYSTEM = (
    "You say how to start a project as a local web server, so the user can look at it. Answer with the one shell "
    "command, run from the project's folder, that starts it. Use only what the files show. Write {port} where the "
    "port number goes and 127.0.0.1 as the host; leave the port out if the program reads it from the PORT "
    "environment variable. If the project is not a web server, answer an empty command."
)


@dataclass(frozen=True)
class Found:
    command: str
    source: str  # the file that declares it


# -- what the project declares ---------------------------------------------------------------------


def declared(folder: Path) -> Found | None:
    """The start command the project declares, or None."""
    for source, read in (
        ("Procfile", _from_procfile),
        ("package.json", _from_package),
        ("Dockerfile", _from_dockerfile),
        ("Makefile", _from_makefile),
    ):
        command = read(read_text(folder, source))
        if command:
            return Found(command, source)
    return None


def read_text(folder: Path, name: str, limit: int = 200_000) -> str:
    """A file of the project, or "": also when the name leads out of it or to a hidden or secret file."""
    try:
        real = (folder / name).resolve()
        parts = real.relative_to(folder.resolve()).parts
        if any(_private(part) for part in parts) or not real.is_file():
            return ""
        with real.open(encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except (OSError, ValueError, RuntimeError):
        return ""


def _private(part: str) -> bool:
    return part.startswith(".") or is_secret(part)


def _from_procfile(text: str) -> str:
    for line in text.splitlines():
        name, _, command = line.partition(":")
        if name.strip() == "web" and command.strip():
            return localise(command.strip())  # start refuses one too long
    return ""


def _from_package(text: str) -> str:
    try:
        scripts = json.loads(text or "{}").get("scripts")
    except (ValueError, AttributeError):
        return ""
    if isinstance(scripts, dict):
        for script, command in (("start", "npm start"), ("dev", "npm run dev")):
            if isinstance(scripts.get(script), str) and scripts[script].strip():
                return command
    return ""


def _from_dockerfile(text: str) -> str:
    """What the image runs (the last stage's ENTRYPOINT and CMD), as it would be run here: on 127.0.0.1, on a
    free port where the file exposes one, with paths in WORKDIR taken in the project's folder. "" when what
    it runs exists only inside the image."""
    lines = _instructions(text)
    start = max((i for i, (name, _) in enumerate(lines) if name == "FROM"), default=0)
    last = dict(lines[start:])
    ports = re.findall(r"(?<!\S)(\d+)(?!\S)", last.get("EXPOSE", "").replace("/tcp", ""))
    entry, entry_shell = _form(last.get("ENTRYPOINT", ""))
    cmd, cmd_shell = _form(last.get("CMD", ""))
    if not entry_shell:
        entry = _unwrapped(entry)
    if entry_shell:
        command = entry[0]  # a shell-form ENTRYPOINT ignores CMD
    elif entry:
        command = shlex.join(entry + ([] if cmd_shell else cmd))
    elif cmd_shell:
        command = cmd[0] if cmd else ""
    elif len(cmd) >= 3 and os.path.basename(cmd[0]) in ("sh", "bash") and cmd[1] == "-c":
        command = cmd[2]
    else:
        command = shlex.join(cmd)
    workdir = last.get("WORKDIR", "").strip().rstrip("/")
    if workdir.startswith("/"):
        command = re.sub(rf"(?<![\w./-]){re.escape(workdir)}/", "./", command)
    words = command.split()
    if words and words[0].startswith(_SYSTEM_BINS):
        command = command.replace(words[0], os.path.basename(words[0]), 1)  # the image's python is our python
    elif words and words[0].startswith(("/", "-")):
        return ""  # a program or a script of the image only, or only the arguments of one
    return localise(command, ports[0] if ports else "")


def _unwrapped(entry: list[str]) -> list[str]:
    """An exec-form ENTRYPOINT without what only the image needs: an init process before the program, and an
    entry script (it prepares the container, then runs CMD). What stays is part of the command."""
    if entry and os.path.basename(entry[0]) in ("tini", "dumb-init"):
        rest = entry[1:]
        while rest and rest[0].startswith("-"):
            flag, rest = rest[0], rest[1:]
            if flag == "--":
                break
        return _unwrapped(rest)
    if entry and entry[0].endswith("entrypoint.sh") and ("/" not in entry[0] or entry[0].startswith("/")):
        return []
    return entry


def _instructions(text: str) -> list[tuple[str, str]]:
    """A Dockerfile's instructions, continuation lines joined, comments left out."""
    found: list[tuple[str, str]] = []
    pending = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if stripped.endswith("\\"):
            pending += stripped[:-1] + " "
            continue
        whole, pending = (pending + stripped).strip(), ""
        if whole:
            name, _, rest = whole.partition(" ")
            found.append((name.upper(), rest.strip()))
    return found


def _form(value: str) -> tuple[list[str], bool]:
    """A CMD or ENTRYPOINT as words, and whether it was the shell form (then one word: the line)."""
    if value.startswith("["):
        try:
            words = json.loads(value)
        except ValueError:
            words = None
        if isinstance(words, list) and all(isinstance(word, str) for word in words):
            return words, False
    return ([value], True) if value else ([], False)


def _from_makefile(text: str) -> str:
    targets = set(re.findall(r"^([A-Za-z0-9_.-]+)[ \t]*:(?![:=])", text, re.M))
    return next((f"make {name}" for name in MAKE_TARGETS if name in targets), "")


def serves_files(command: str) -> bool:
    """Whether the command is a bare file server. It hands out every file of the folder, the hidden and secret
    ones too, so the app never offers one on its own: a folder of pages is served by the preview itself."""
    return re.search(r"(?<![\w-])(?:http\.server|SimpleHTTPServer|http-server)(?![\w.-])", command) is not None


def localise(command: str, port: str = "") -> str:
    """The command as a preview runs it: it listens on this computer only, and where the port is a number that
    can be replaced (the exposed one, or the value of `--port`), on the free port the app chose."""
    command = re.sub(r"(?<![\d.])0\.0\.0\.0(?![\d.])", "127.0.0.1", command).replace("[::]", "[::1]")
    if port:
        command = re.sub(rf"(?<![\w.]){port}(?![\w.])", "{port}", command)
    return re.sub(r"(--port[= ])\d+(?![\w.])", r"\g<1>{port}", command).strip()


# -- what the model reads when nothing is declared -------------------------------------------------


def facts(folder: Path, limit: int) -> str:
    """What the model is shown of the project, at most `limit` characters: its file list, the commands its notes
    give, its manifests and the heads of its entry files. The files share what the list leaves, so that a long
    one does not push the others out of a small model's context."""
    names = list(_files(folder))
    listing = ("Files:\n" + "\n".join(names[:_LISTED]))[: limit // 3]
    wanted: list[tuple[str, str]] = []  # (heading, text)
    for name in names:
        base = name.rsplit("/", 1)[-1]
        if "/" not in name and (base.upper().startswith("README") or base == "AGENTS.md"):
            text = read_text(folder, name)
            blocks = re.findall(r"^```[^\n]*\n(.*?)^```", text, re.M | re.S)
            wanted.append((f"Commands in {name}:", "\n".join(blocks) if blocks else text))
    wanted += [(f"{name}:", read_text(folder, name)) for name in names if name in MANIFESTS]
    entries = [name for name in names if Path(name).stem.lower() in ENTRY_NAMES and Path(name).suffix not in ("", ".md", ".json")]
    wanted += [(f"{name}:", read_text(folder, name)) for name in entries[:_ENTRIES]]  # shallow first, as listed
    share = min(_PART, max(200, (limit - len(listing)) // max(1, len(wanted))))
    return "\n\n".join([listing, *(f"{heading}\n{text}"[:share] for heading, text in wanted)])[:limit]


def _files(folder: Path) -> Iterator[str]:
    """The project's files, a few levels deep, shallow first: without hidden, secret and fetched ones."""
    found: list[str] = []
    walked = 0
    for current, folders, names in os.walk(folder):
        relative = Path(current).relative_to(folder)
        walked += len(folders) + len(names)
        folders[:] = [] if len(relative.parts) >= _DEPTH - 1 else sorted(
            name for name in folders if name not in _SKIP_FOLDERS and not _private(name)
        )  # fmt: skip
        found += [(relative / name).as_posix() for name in names if not _private(name)]
        if walked >= _WALKED:
            break
    yield from sorted(found, key=lambda name: (name.count("/"), name))


def clean(answer: str) -> str:
    """The command in the model's words, or "" when it gave none that can be run."""
    lines = [line.strip().strip("`").strip() for line in answer.replace("\0", "").splitlines()]
    command = next((line for line in lines if line), "")
    command = localise(command.removeprefix("$ "))
    return command if len(command) <= COMMAND_LENGTH else ""


async def guess(client: httpx.AsyncClient, base_url: str, told: str) -> str:
    """The start command the model reads out of the project's files, or "". Raises structured.StructuredError."""
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": told}]
    text = await structured.ask_json(client, base_url, messages, ANSWER_TOKENS, SCHEMA)
    try:
        command = json.loads(text).get("command")
    except (ValueError, AttributeError):
        raise structured.StructuredError("the answer was not a form with a command") from None
    return clean(command) if isinstance(command, str) else ""
