"""A trial run: start the program the way its user would, and use it.

Whatever the language or framework, a program is checked from the outside:

- It is started with its real start command, in a temporary copy of the project, so
  what it writes (databases, uploads) does not touch the user's files. The project's
  own executables come first on PATH, and $PORT names a free port.
- A server is found by the address it prints or a port it opens, then used as a
  browser user would: the home page, every link, every form (filled in, deleting ones
  last), the pages again once they have data, the GET endpoints of an OpenAPI
  description if it publishes one, and the route-like paths written in its code.
- A program that is not a server must exit cleanly, or still be running when the
  time is up (it may be waiting for input). One that is still at work then (a test
  suite, a build) is waited for longer: how it ends is what the trial is for.
- A command that hands its work to a service of the computer (a container engine) is not
  for a trial: no copy holds what it does (`works_outside`).

What goes wrong is reported in plain words, followed by the program's own output:
that is where its error messages and stack traces are, in any language.

It runs in the sandbox of agent/sandbox.py when there is one (decision 93): only the copy
and ~/.cache are writable, secrets are hidden, so code that writes to an absolute path (a
database at /home/...) is refused there, in the report's output. Without a sandbox (none
installed, or Windows) such a write still goes through: the copy cannot redirect another
process's file access.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from meitapo import secretfiles

from meitapo.agent import pages as html_pages
from meitapo.agent import permissions, sandbox, serving

SERVER_WAIT = 30.0  # seconds a server gets to start: a slow laptop imports a framework slowly
PROGRAM_WAIT = 20.0
BUSY_WAIT = 120.0  # a program still at work when its time is up gets this long, as a command does
STEP = 5.0  # between two looks at whether it is at work
REQUEST_TIMEOUT = 15.0
MAX_REQUESTS = 60
OUTPUT_LIMIT = 3000  # characters of the program's output kept for the report
MAX_COPY_BYTES = 200 * 1024 * 1024
OPENAPI_PATHS = ("/openapi.json", "/api/openapi.json", "/swagger.json", "/v3/api-docs")
CODE_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".go", ".rs", ".rb", ".php", ".java", ".kt", ".cs"}

_LINKED = {".venv", "venv", "env", "node_modules", "target"}  # big, and only read: linked, not copied
_SKIPPED = {".git", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
# A request log line of a request that did not fail on the server: `"GET /x HTTP/1.1" 200`
# (most servers) or `GET /x 200 3 ms` (morgan); the status comes right after the request.
_ACCESS_LOG = re.compile(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS) /\S*(?: HTTP/[\d.]+)?\"?\s+[1-4]\d\d\b")
# A program that asks for input gets none in a trial (stdin is empty), and says so
# like this in Python, Java, Node, Go, C#, Ruby, …
_NEEDS_INPUT = re.compile(
    r"EOFError|EOF when reading|end of file|NoSuchElementException|ERR_USE_AFTER_CLOSE|unexpected EOF|"
    r"end of stream|readline\(\): EOF",
    re.I,
)
# What a program that broke says when it does not exit: a server's own word that it did not come up, or an
# exception with the trace that led to it.
_DID_NOT_COME_UP = re.compile(r"(?i:startup failed|failed to start|app crashed)|[Ee]rror: listen|^Failed running")
_EXCEPTION = re.compile(r"^(?:[\w.]+\.)?\w*(?:Error|Exception):")
_TRACE = re.compile(r"^Traceback \(most recent call last\)|^\s+at ", re.M)
# A server naming where it serves (not any address: a database's in an error is one too).
_SAYS_IT_SERVES = re.compile(
    r"\b(?:running on|listening (?:on|at)|serving (?:on|at))\b.*(?:https?://|port\b)|^\s*Local:\s+http", re.I | re.M
)
# Lines that belong to the one before them: a stack, the rest of an error's fields, node's closing words.
_GOES_WITH_THE_LAST = re.compile(r"^(?:\s|[{}\[\]()]|Node\.js v|exit status )|^$")
_LAST_LINES = 30
_ROUTE_LITERAL = re.compile(r"""["'`](/[A-Za-z0-9_\-./{}<>:]{0,60})["'`]""")
# Programs that hand the work to a service of the computer, or of another one.
_OUTSIDE = (
    "docker", "docker-compose", "podman", "podman-compose", "nerdctl", "kubectl", "helm", "minikube", "vagrant",
    "systemctl", "terraform", "tofu",
)  # fmt: skip
_SAYS_OUTSIDE = re.compile(rf"(?:^|[\s;&|(])(?:{'|'.join(_OUTSIDE)})(?=\s)")  # in a line the rules cannot read
_NOT_ROUTES = re.compile(r"^/(usr|home|tmp|etc|dev|bin|var|opt|proc|sys|static|assets)\b|//|\.\w{2,4}$")
_PARAMETER = re.compile(r"<(?:\w+(?:\([^)]*\))?:)?\w+>|\{\w+(?::\w+)?\}|:\w+")


@dataclass
class TrialResult:
    ok: bool
    skipped: bool = False  # no safe copy could be made: no code was run
    problems: list[str] = field(default_factory=list)
    output: str = ""  # the program's own output, trimmed, with the project's real paths
    url: str | None = None  # where it served
    port_from_env: bool = False  # it listened on $PORT, not on a port of its own
    pages: int = 0
    forms: int = 0
    note: str = ""
    unfinished: bool = False  # it was still at work when the time was up: how it ends is not known
    requests: set[str] = field(default_factory=set)  # "GET /x" of each one the server answered, without queries

    def report(self) -> str:
        """For the user's card and the model: the problems come last, where a reader
        (and the "same error again?" check) looks."""
        lines = []
        if self.url:
            lines.append(f"Served at {self.url}; opened {self.pages} pages and sent {self.forms} forms.")
        if self.note:
            lines.append(self.note)
        if self.output.strip():
            lines += ["Program output (last lines):", self.output.rstrip()]
        lines += ["Problems:", *(f"- {p}" for p in self.problems)] if self.problems else ["ok"]
        return "\n".join(lines)

    def signature(self) -> str:
        """The same problems and the same last error mean the last fix changed nothing."""
        errors = re.findall(r"^\s*([\w.]*(?:Error|Exception)\b.*)$", self.output, re.M)
        # No English error word (a compiler or make in another language says "помилка"):
        # the last line it printed. Without it every failure looked the same, and a fix
        # that moved the build on to the next error was taken for no progress.
        lines = [line.strip() for line in self.output.splitlines() if line.strip()]
        last = errors[-1] if errors else lines[-1] if lines else ""
        return re.sub(r"\d+", "#", "\n".join(self.problems) + "\n" + last)


def works_outside(command: str) -> bool:
    """The command's work is done by a service outside the project's folder, so a copy of the folder holds none of
    it: `docker compose up` in a copy replaced the project's running containers with ones mounted on the copy."""
    found = permissions.commands_in(command)
    if found is None:
        return _SAYS_OUTSIDE.search(command) is not None
    return any(permissions.program(words[0]) in _OUTSIDE for words in found)


def _wait(
    process: subprocess.Popen, output: serving.Output, port: int, busy_before: set[int], limit: float,
    stop: threading.Event | None,
) -> tuple[tuple[str, int] | None, bool, float]:  # fmt: skip
    """Where the program serves (None: nowhere), whether it was still at work at the end, and the seconds waited:
    until it serves, exits, or only waits at `limit`; at work, until BUSY_WAIT."""
    started, step = time.monotonic(), min(STEP, limit / 4)
    while True:
        work = serving.Work(process, output)
        served = serving.wait_for_server(process, output, port, busy_before, step)
        waited = time.monotonic() - started
        if served or process.poll() is not None or (stop is not None and stop.is_set()):
            return served, False, waited
        busy = work.went_on()
        if waited >= (max(limit, BUSY_WAIT) if busy else limit):
            return None, busy, waited


def trial(
    command: str,
    root: Path,
    kind: str,
    bin_dir: str = "",
    wait: float | None = None,
    confine: Callable[[Path], sandbox.Confinement | None] | None = None,
    stop: threading.Event | None = None,
) -> TrialResult:
    """Run `command` (a shell command; {port} is filled in) as a trial of the project in
    `root`. `kind` is what the plan expects: "server" or "program". `confine` gives the
    sandbox for the copy's folder (None, or returning None: no sandbox). `stop`: set when
    the task was stopped, so a busy program is not kept going."""
    with tempfile.TemporaryDirectory(prefix="meitapo-trial-") as temp:
        copy = Path(temp) / (root.name or "project")
        in_copy = _copy_project(root, copy)
        if not in_copy:
            return TrialResult(
                ok=False,
                skipped=True,
                problems=["Trial run skipped: the project is too large to copy safely; no code was executed."],
                note="The original project was left untouched. Reduce generated or dependency files, then retry.",
            )
        where = copy
        port = serving.free_port()
        busy_before = serving.busy_ports()
        env = dict(
            os.environ, PORT=str(port), PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1",
            NO_COLOR="1", BROWSER="none", CI="1",
        )  # fmt: skip
        tool_bin = root / bin_dir if bin_dir and (root / bin_dir).is_dir() else None
        process = serving.start(
            command.replace("{port}", str(port)), where, env, confine(where) if confine else None, tool_bin=tool_bin
        )
        output = serving.Output(process)
        result = TrialResult(ok=True)
        try:
            limit = wait if wait is not None else (SERVER_WAIT if kind == "server" else PROGRAM_WAIT)
            served, busy, waited = _wait(process, output, port, busy_before, limit, stop)
            if served:
                host, served_port = served
                result.url = f"http://{host}:{served_port}"
                result.port_from_env = served_port == port
                base = f"http://{'[::1]' if host == '::1' else '127.0.0.1'}:{served_port}"
                # A connection per request: a server closes one after an answer that failed, and a request
                # sent into it read as "the server stopped answering", and ended the crawl.
                fresh = httpx.Limits(max_keepalive_connections=0)
                with httpx.Client(timeout=REQUEST_TIMEOUT, follow_redirects=False, trust_env=False, limits=fresh) as client:
                    _use_site(client, base, root, result, can_write=in_copy)
            elif process.poll() is not None:
                code = process.returncode
                if code != 0 and kind != "server" and _NEEDS_INPUT.search(output.text()[-1500:]):
                    result.note = "It stopped when its input ended: it reads input, which a trial cannot type."
                elif code != 0:
                    result.problems.append(f"The program stopped with exit code {code}.")
                elif kind == "server":
                    result.problems.append(
                        f"`{command}` finished at once instead of starting a server: it may define the app "
                        "without running it. Change the start command, or make the program start its server."
                    )
            elif kind == "server":
                result.problems.append(f"`{command}` kept running but opened no port within {waited:.0f} s.")
            elif _broke_down(output.text()):
                # Running is not working: a server's reloader outlives the server it failed to start.
                result.problems.append(f"`{command}` kept running but served nothing, and printed an error.")
            elif busy:
                result.unfinished = True
                result.note = f"Still at work after {waited:.0f} s, when it was stopped: how it would have ended is not known."
            else:
                result.note = f"Still running after {waited:.0f} s (stopped); it may be waiting for input."
        finally:
            serving.stop(process)
            output.join()
        result.output = _trim(output.text()).replace(str(copy), str(root))
        result.ok = not result.problems
        return result


def _broke_down(output: str) -> bool:
    """A program that stays running said last that it broke. An error it went on after is one it dealt with,
    unless it had said it serves: it serves nothing (a reloader whose server died)."""
    lines = output.splitlines()[-_LAST_LINES:]
    if _SAYS_IT_SERVES.search(output) and _TRACE.search("\n".join(lines)):
        return True
    said = next((line for line in reversed(lines) if not _GOES_WITH_THE_LAST.match(line)), "")
    if _DID_NOT_COME_UP.search(said) or any(line.startswith("panic:") for line in lines):
        return True
    return bool(_EXCEPTION.match(said) and _TRACE.search("\n".join(lines)))


# -- using a site -----------------------------------------------------------------------------


def _use_site(client: httpx.Client, base: str, root: Path, result: TrialResult, can_write: bool) -> None:
    api = _openapi_paths(client, base)
    guessed = _route_literals(root)
    seen: set[str] = set()
    forms: dict[tuple, tuple[str, html_pages.Form]] = {}
    sent: set[tuple] = set()
    budget = [MAX_REQUESTS]

    def problem(text: str) -> None:
        if text not in result.problems:
            result.problems.append(text)

    def fetch(method: str, path: str, data: dict | None = None) -> httpx.Response | None:
        if budget[0] <= 0:
            return None
        budget[0] -= 1
        try:
            if method == "GET":
                response = client.get(base + path, params=data or None)
            else:
                response = client.request(method, base + path, data=data or {})
            result.requests.add(f"{method} {path.split('?', 1)[0]}")
            return response
        except httpx.TimeoutException:
            problem(f"{method} {path} got no answer within {REQUEST_TIMEOUT:.0f} s.")
        except httpx.TransportError:
            problem(f"The server stopped answering ({method} {path}).")
            budget[0] = 0
        return None

    def crawl(start: list[tuple[str, str, str]]) -> None:
        """Visit paths breadth-first; each comes with why it is visited: home, link (from
        a page), redirect, api or guess. Only what a user could reach must work."""
        queue = list(start)
        while queue and budget[0] > 0:
            path, why, origin = queue.pop(0)
            if path in seen:
                continue
            seen.add(path)
            response = fetch("GET", path)
            if response is None:
                continue
            result.pages += 1
            status = response.status_code
            if status >= 500:
                problem(f"GET {path} ({_why(why, origin)}) answered {status}{_brief(response)}.")
            elif 400 <= status and status not in (401, 403):
                if why in ("link", "redirect") or (why == "home" and status != 404):
                    problem(f"GET {path} ({_why(why, origin)}) answered {status}{_brief(response)}.")
            if 300 <= status < 400:
                target = html_pages.local_path(path, response.headers.get("location"))
                if target:
                    queue.append((target, "redirect", path))
            if "html" not in response.headers.get("content-type", ""):
                continue
            text = response.text
            for form in html_pages.forms(text, path):
                if form.method not in ("GET", "POST"):
                    problem(
                        f'A form on {path} uses method="{form.method}", which browsers do not support '
                        "(they send it as GET); use POST."
                    )
                    continue
                forms.setdefault((form.method, form.target, tuple(sorted(form.data))), (path, form))
            queue += [(link, "link", path) for link in html_pages.links(text, path)]

    def submit(deleting: bool) -> None:
        for key, (page, form) in list(forms.items()):
            if key in sent or form.deletes != deleting or budget[0] <= 0:
                continue
            sent.add(key)
            response = fetch(form.method, form.target, form.data)
            if response is None:
                continue
            result.forms += 1
            status = response.status_code
            if status >= 500 or (400 <= status and status not in (401, 403)):
                fields = ", ".join(f"{k}={v}" for k, v in form.data.items()) or "no fields"
                problem(
                    f"The form on {page} ({form.method} {form.target} with {fields}) answered "
                    f"{status}{_brief(response)}."
                )
            elif 300 <= status < 400:
                target = html_pages.local_path(form.target, response.headers.get("location"))
                if target:
                    seen.discard(target)
                    crawl([(target, "redirect", form.target)])

    def everything() -> None:
        # What a user reaches from the home page first, so a broken page is reported as
        # the link to it; then what only the API description or the code names.
        crawl([("/", "home", "")])
        crawl([(p, "api", "") for p in api] + [(p, "guess", "") for p in guessed])

    everything()
    if can_write:
        submit(deleting=False)  # create something first...
        seen.clear()
        everything()  # ...so item pages exist and per-item forms appear
        submit(deleting=False)
        submit(deleting=True)


def _why(why: str, origin: str) -> str:
    return {
        "home": "the home page",
        "link": f"a link on {origin}",
        "redirect": f"a redirect from {origin}",
        "api": "listed in the OpenAPI description",
        "guess": "a route in the code",
    }[why]


def _brief(response: httpx.Response) -> str:
    """A short excerpt of an error answer: JSON as is, HTML as its title or text."""
    text = response.text.strip()
    if not text:
        return ""
    if "html" in response.headers.get("content-type", ""):
        title = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        text = title.group(1) if title else re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return f": {text[:200]}" if text else ""


def _openapi_paths(client: httpx.Client, base: str) -> list[str]:
    """GET endpoints from an OpenAPI description, when the app publishes one (a standard,
    not a framework); endpoints that need query parameters are left out."""
    for where in OPENAPI_PATHS:
        try:
            response = client.get(base + where)
            spec = response.json() if response.status_code == 200 else None
        except (httpx.HTTPError, ValueError):
            continue
        if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
            continue
        out = []
        for path, operations in spec["paths"].items():
            get = operations.get("get") if isinstance(operations, dict) else None
            if not isinstance(get, dict):
                continue
            parameters = get.get("parameters") or []
            if any(isinstance(p, dict) and p.get("in") == "query" and p.get("required") for p in parameters):
                continue
            out.append(_PARAMETER.sub("1", path))
        return out
    return []


def _route_literals(root: Path, limit: int = 30) -> list[str]:
    """Strings in the code that look like the app's own URL paths ("/reviews",
    "/items/{id}"), with every parameter set to 1. A guess: a 404 there is no problem,
    a crash is."""
    found: dict[str, None] = {}
    for path in _code_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in _ROUTE_LITERAL.finditer(text):
            literal = match.group(1)
            if literal != "/" and not _NOT_ROUTES.search(literal):
                found.setdefault(_PARAMETER.sub("1", literal))
            if len(found) >= limit:
                return list(found)
    return list(found)


def _code_files(root: Path, limit: int = 200) -> list[Path]:
    out: list[Path] = []
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _LINKED and d not in _SKIPPED and not d.startswith(".")]
        out += [Path(folder) / n for n in names if Path(n).suffix in CODE_SUFFIXES]
        if len(out) >= limit:
            break
    return out[:limit]


# -- the process ------------------------------------------------------------------------------


def _copy_project(root: Path, copy: Path) -> bool:
    """Copy the project for the trial; heavy dependency folders are linked. False when
    it is too large (then the trial runs in place, without sending forms)."""
    size = 0
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d not in _LINKED and d not in _SKIPPED]
        for name in names:
            try:
                size += (Path(folder) / name).stat().st_size
            except OSError:
                pass
        if size > MAX_COPY_BYTES:
            return False
    copy.mkdir(parents=True)
    for entry in root.iterdir():
        target = copy / entry.name
        if entry.name in _SKIPPED:
            continue
        if entry.name in _LINKED:
            try:
                target.symlink_to(entry, target_is_directory=entry.is_dir())
                continue
            except OSError:  # no symlinks (Windows without the right): copy instead
                pass
        if entry.is_dir() and not entry.is_symlink():
            shutil.copytree(entry, target, symlinks=True, ignore=_not_copied, copy_function=_copy_file)
        elif not _is_secret_link(entry):
            _copy_file(entry, target, follow_symlinks=False)
    return True


def _not_copied(folder: str, names: list[str]) -> set[str]:
    """What copytree leaves out: git's and the tools' folders, and a link to a secret file."""
    return set(shutil.ignore_patterns(*_SKIPPED)(folder, names)) | {
        name for name in names if _is_secret_link(Path(folder) / name)
    }


def _is_secret_link(path: Path) -> bool:
    """A link (any name) to a file of secret values: the copy would read the real one through it."""
    try:
        return path.is_symlink() and secretfiles.holds_values(path.resolve()) and not path.resolve().is_dir()
    except (OSError, RuntimeError):
        return True


def _copy_file(source: str | os.PathLike[str], target: str | os.PathLike[str], *, follow_symlinks: bool = True) -> str | os.PathLike[str]:
    """A file of the project into the trial's copy. A file of secret values is not copied: its sample is, under
    its name (none: nothing), so the program runs with values that are no one's (decision 119)."""
    if secretfiles.holds_values(Path(source).name):
        sample = secretfiles.sample_for(Path(source))
        if sample is not None:
            shutil.copy2(sample, target)
        return target
    return shutil.copy2(source, target, follow_symlinks=follow_symlinks)


def _trim(text: str) -> str:
    """The program's output without successful request logs (they would push its error
    messages out), cut to the end, where errors are."""
    lines = [line for line in text.splitlines() if not _ACCESS_LOG.search(line)]
    kept = "\n".join(lines)
    return kept if len(kept) <= OUTPUT_LIMIT else "[…]\n" + kept[-OUTPUT_LIMIT:]
