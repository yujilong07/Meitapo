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
  time is up (it may be waiting for input).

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
import signal
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import psutil

from meitapo.agent import pages as html_pages
from meitapo.agent import sandbox

SERVER_WAIT = 30.0  # seconds a server gets to start: a slow laptop imports a framework slowly
PROGRAM_WAIT = 20.0
REQUEST_TIMEOUT = 15.0
MAX_REQUESTS = 60
OUTPUT_LIMIT = 3000  # characters of the program's output kept for the report
MAX_COPY_BYTES = 200 * 1024 * 1024
COMMON_PORTS = (8000, 5000, 3000, 8080, 8501, 4200, 5173, 4000, 8888)
OPENAPI_PATHS = ("/openapi.json", "/api/openapi.json", "/swagger.json", "/v3/api-docs")
CODE_SUFFIXES = {".py", ".js", ".mjs", ".cjs", ".ts", ".go", ".rs", ".rb", ".php", ".java", ".kt", ".cs"}

_LINKED = {".venv", "venv", "env", "node_modules", "target"}  # big, and only read: linked, not copied
_SKIPPED = {".git", "__pycache__", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
_ANNOUNCED = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\])(?::(\d{2,5}))|\bport\D{1,3}(\d{2,5})\b", re.I)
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
_ROUTE_LITERAL = re.compile(r"""["'`](/[A-Za-z0-9_\-./{}<>:]{0,60})["'`]""")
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


def trial(
    command: str,
    root: Path,
    kind: str,
    bin_dir: str = "",
    wait: float | None = None,
    confine: Callable[[Path], sandbox.Confinement | None] | None = None,
) -> TrialResult:
    """Run `command` (a shell command; {port} is filled in) as a trial of the project in
    `root`. `kind` is what the plan expects: "server" or "program". `confine` gives the
    sandbox for the copy's folder (None, or returning None: no sandbox)."""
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
        port = _free_port()
        busy_before = _busy_ports()
        env = dict(
            os.environ, PORT=str(port), PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1",
            NO_COLOR="1", BROWSER="none", CI="1",
        )  # fmt: skip
        if bin_dir and (root / bin_dir).is_dir():
            env["PATH"] = f"{root / bin_dir}{os.pathsep}{env.get('PATH', '')}"
        process = _start(command.replace("{port}", str(port)), where, env, confine(where) if confine else None)
        output = _Output(process)
        result = TrialResult(ok=True)
        try:
            limit = wait if wait is not None else (SERVER_WAIT if kind == "server" else PROGRAM_WAIT)
            served = _wait_for_server(process, output, port, busy_before, limit)
            if served:
                host, served_port = served
                result.url = f"http://{host}:{served_port}"
                result.port_from_env = served_port == port
                base = f"http://{'[::1]' if host == '::1' else '127.0.0.1'}:{served_port}"
                with httpx.Client(timeout=REQUEST_TIMEOUT, follow_redirects=False, trust_env=False) as client:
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
                result.problems.append(f"`{command}` kept running but opened no port within {limit:.0f} s.")
            else:
                result.note = f"Still running after {limit:.0f} s (stopped); it may be waiting for input."
        finally:
            _stop(process)
            output.join()
        result.output = _trim(output.text()).replace(str(copy), str(root))
        result.ok = not result.problems
        return result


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
                return client.get(base + path, params=data or None)
            return client.request(method, base + path, data=data or {})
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
            shutil.copytree(entry, target, symlinks=True, ignore=shutil.ignore_patterns(*_SKIPPED))
        else:
            shutil.copy2(entry, target, follow_symlinks=False)
    return True


def _start(
    command: str, cwd: Path, env: dict[str, str], confinement: sandbox.Confinement | None = None
) -> subprocess.Popen:
    posix = os.name == "posix"
    line: list[str] | str = ["bash", "-lc", command] if posix else command
    if confinement is not None:
        line = sandbox.argv(confinement, command, cwd)
    return subprocess.Popen(
        line,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=posix,
        shell=not posix,
    )


def _stop(process: subprocess.Popen) -> None:
    """Stop the program and everything it started (a reloader, worker processes)."""
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        process.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass


class _Output:
    """Collects the program's output on a thread while the trial goes on."""

    def __init__(self, process: subprocess.Popen) -> None:
        self._lines: list[str] = []
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._read, args=(process,), daemon=True)
        self._thread.start()

    def _read(self, process: subprocess.Popen) -> None:
        assert process.stdout is not None
        for raw in process.stdout:
            with self._lock:
                self._lines.append(raw.decode(errors="replace").rstrip("\n"))
                if len(self._lines) > 4000:
                    del self._lines[:1000]

    def text(self) -> str:
        with self._lock:
            return "\n".join(self._lines)

    def join(self) -> None:
        self._thread.join(timeout=3)


def _wait_for_server(
    process: subprocess.Popen, output: _Output, port: int, busy_before: set[int], wait: float
) -> tuple[str, int] | None:
    """(host, port) once the program serves: on a port it printed, on $PORT, or on a
    common port. A port something listened on before it started is never taken for it
    (a program that printed "port 8000" and failed to bind it, or named another service's
    address, would have the trial test that other program). None if it exits or time
    runs out."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return None
        announced = [int(a or b) for a, b in _ANNOUNCED.findall(output.text())]
        for candidate in (p for p in [*announced, port, *COMMON_PORTS] if p not in busy_before):
            host = _host(candidate)
            if host:
                return host, candidate
        time.sleep(0.25)
    return None


_LOOPBACK_OR_ANY = {"127.0.0.1", "::1", "0.0.0.0", "::", "::ffff:127.0.0.1"}


def _busy_ports() -> set[int]:
    """The ports something listens on now where the trial probes (loopback, or every
    address): every one where the system tells (Linux, Windows), else the common ones
    probed (macOS lists other users' sockets only to root). A port held on a LAN address
    does not stop the program from serving it on 127.0.0.1."""
    try:
        listening = {
            c.laddr.port for c in psutil.net_connections("inet")
            if c.status == psutil.CONN_LISTEN and c.laddr.ip in _LOOPBACK_OR_ANY
        }  # fmt: skip
    except (psutil.Error, OSError):
        listening = set()
    return listening | {p for p in COMMON_PORTS if _host(p)}


def _host(port: int) -> str | None:
    """The loopback address something listens on at `port`, or None."""
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.2)
                if probe.connect_ex((host, port)) == 0:
                    return host
        except OSError:
            continue
    return None


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _trim(text: str) -> str:
    """The program's output without successful request logs (they would push its error
    messages out), cut to the end, where errors are."""
    lines = [line for line in text.splitlines() if not _ACCESS_LOG.search(line)]
    kept = "\n".join(lines)
    return kept if len(kept) <= OUTPUT_LIMIT else "[…]\n" + kept[-OUTPUT_LIMIT:]
