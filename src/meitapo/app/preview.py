"""A preview of what the model built (decision 101): the project's site or service, started for the user
and shown in a native window of its own, never in the app's page.

Two ways to start it, both chosen by the user in the preview sheet, and the press of "start" is the approval:

- `static`: a folder of files (an `index.html`). Meitapo serves it itself on 127.0.0.1 (`StaticSite`): nothing
  of the project is run; files that start with a dot, ones that look like secrets and anything that leads out
  of the folder are not served.
- `command`: a start command (`npm run dev`, `python3 app.py`), run in the project's folder in the sandbox
  of agent/sandbox.py when there is one (the project's folder writable, secrets hidden), with `$PORT` (and
  `{port}` in the command) naming a free port. The server is found by what it prints or the port it opens
  (agent/serving.py). It ends with Meitapo.

The page is untrusted code: its address is its own port on 127.0.0.1, so it is another origin than the app's
(it has neither the app's token nor its storage), and the app's API refuses a request that does not come
from the app's own origin. The window is the preview: closing it stops the preview. One preview at a time per
project, a few in all.

Errors the user sees are Refusals with codes the interface translates.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import threading
import time
import uuid
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict

from meitapo.agent import sandbox, serving, toolchains
from meitapo.app.events import EventBus
from meitapo.errors import Refusal
from meitapo.github.pull import is_secret

log = logging.getLogger(__name__)

Kind = Literal["static", "command"]
State = Literal["starting", "running", "failed", "ended", "stopped"]
Reason = Literal["", "exited", "no_port", "spawn_failed"]

START_WAIT = 60.0  # seconds a server gets to open its port: a slow laptop imports a framework slowly
MAX_PREVIEWS = 4
LOG_TAIL = 4000  # characters of a preview's output the sheet shows
COMMAND_LENGTH = 1000
INDEX_NAMES = ("index.html", "index.htm")
_LISTING_LIMIT = 2000  # names looked at when a folder's toolchain is guessed


class Suggestion(BaseModel):
    """What the sheet offers to start: a start command the project declares, else its static site, else nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["static", "command", "none"]
    command: str = ""  # for `command`
    entry: str = ""  # for `static`: the page that opens
    source: str = ""  # where the command was read from: Procfile, package.json


class PreviewView(BaseModel):
    """What the interface shows of a preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    project_id: str
    title: str
    folder: str  # as the user knows it (~/shop)
    kind: Kind
    command: str  # "" for a static site
    state: State
    url: str  # "" until it serves
    window: bool  # a window of its own shows it (not so in a headless run: the address is the way in)
    sandbox: Literal["on", "off", "none"]  # "none": nothing is run (a static site)
    sandbox_code: str  # why there is none, when there is none (a stable code)
    reason: Reason  # why it failed
    exit_code: int | None
    started: float


class Windows(Protocol):
    """The preview's native windows: the desktop app's (app/desktop.py); a run without a window has none."""

    def open(self, key: str, title: str, url: str, on_closed: Callable[[], None]) -> None: ...

    def close(self, key: str) -> None: ...


# -- what to offer -----------------------------------------------------------------------------


def suggest(folder: Path) -> Suggestion:
    """The preview a project offers, read from what it declares (no framework is known here): a `Procfile`'s
    web process, or `package.json`'s `start` or `dev` script; else a static site (an `index.html`)."""
    procfile = _read(folder / "Procfile")
    for line in procfile.splitlines():
        name, _, command = line.partition(":")
        if name.strip() == "web" and command.strip():
            return Suggestion(kind="command", command=command.strip()[:COMMAND_LENGTH], source="Procfile")
    try:
        scripts = json.loads(_read(folder / "package.json") or "{}").get("scripts")
    except (ValueError, AttributeError):
        scripts = None
    if isinstance(scripts, dict):
        for script, command in (("start", "npm start"), ("dev", "npm run dev")):
            if isinstance(scripts.get(script), str) and scripts[script].strip():
                return Suggestion(kind="command", command=command, source="package.json")
    for name in INDEX_NAMES:
        if (folder / name).is_file():
            return Suggestion(kind="static", entry=name)
    return Suggestion(kind="none")


def has_page(folder: Path) -> bool:
    """The folder has a page a static preview can show."""
    return any((folder / name).is_file() for name in INDEX_NAMES)


def _read(path: Path, limit: int = 200_000) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            return handle.read(limit)
    except OSError:
        return ""


def _tool_bin(folder: Path) -> Path | None:
    """The project's own `bin` folder of its toolchain (node_modules/.bin, .venv/bin), put first on PATH."""
    names: list[str] = []
    try:
        for count, entry in enumerate(folder.iterdir()):
            if count >= _LISTING_LIMIT:
                break
            names.append(entry.name)
    except OSError:
        return None
    chain = toolchains.detect(names)
    if chain is None or not chain.bin:
        return None
    path = folder / chain.bin
    return path if path.is_dir() else None


# -- a static site -------------------------------------------------------------------------------


class StaticSite:
    """Serves a folder's files on 127.0.0.1 and nothing else: GET and HEAD, no listing, no file whose name
    starts with a dot or looks like a secret, no path that leaves the folder (a symlink included), no request
    for another host name (a page on the internet could otherwise reach it through a rebound name)."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.lines: list[str] = []  # the requests and how they were answered, for the sheet's log
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self.port = 0

    def start(self) -> int:
        site = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "Meitapo-preview"

            def do_GET(self) -> None:
                self._serve(send_body=True)

            def do_HEAD(self) -> None:
                self._serve(send_body=False)

            def _serve(self, send_body: bool) -> None:
                found = site.find(self.path, self.headers.get("Host", ""))
                if found is None:
                    self._reply(404, b"Not found\n", "text/plain; charset=utf-8", send_body)
                    return
                try:
                    data = found.read_bytes()
                except OSError:
                    self._reply(404, b"Not found\n", "text/plain; charset=utf-8", send_body)
                    return
                kind = mimetypes.guess_type(found.name)[0] or "application/octet-stream"
                self._reply(200, data, kind + ("; charset=utf-8" if kind.startswith("text/") or kind.endswith("javascript") else ""), send_body)

            def _reply(self, status: int, data: bytes, kind: str, send_body: bool) -> None:
                site.note(f"{self.command} {self.path.split('?', 1)[0][:200]} {status}")  # before the answer: the log is
                self.send_response(status)  # complete by the time the page is
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")  # a reload shows the files as they are now
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if send_body:
                    self.wfile.write(data)

            def log_message(self, *args: object) -> None:
                return

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self._server.server_address[1])
        threading.Thread(target=self._server.serve_forever, name="meitapo-preview-site", daemon=True).start()
        return self.port

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None

    def note(self, line: str) -> None:
        with self._lock:
            self.lines.append(line)
            del self.lines[:-200]

    def text(self) -> str:
        with self._lock:
            return "\n".join(self.lines)

    def find(self, target: str, host: str) -> Path | None:
        """The file a request names, or None: it is not served."""
        try:
            name = urlsplit("//" + host).hostname
        except ValueError:
            return None
        if name not in ("127.0.0.1", "localhost", "::1"):
            return None
        path = unquote(urlsplit(target).path)
        if "\0" in path or "\\" in path or not path.startswith("/"):
            return None
        parts = [part for part in path.split("/") if part]
        if any(part.startswith(".") or is_secret(part) for part in parts):
            return None
        try:
            real = self.root.joinpath(*parts).resolve()
            real.relative_to(self.root)  # a symlink that leads out is what it points to
        except (ValueError, OSError, RuntimeError):
            return None
        if real.is_dir():
            real = next((real / name for name in INDEX_NAMES if (real / name).is_file()), real)
        if not real.is_file() or real.name.startswith(".") or is_secret(real.name):
            return None
        return real


# -- the service -----------------------------------------------------------------------------------


class _Preview:
    """One preview as the service keeps it (mutable: the state the app works on)."""

    def __init__(self, project_id: str, title: str, folder: str, kind: Kind, command: str, sandbox_state: str, code: str) -> None:
        self.id = uuid.uuid4().hex[:12]
        self.project_id, self.title, self.folder, self.kind, self.command = project_id, title, folder, kind, command
        self.sandbox, self.sandbox_code = ("none" if kind == "static" else sandbox_state), code
        self.state: State = "starting"
        self.url = ""
        self.window = False
        self.reason: Reason = ""
        self.exit_code: int | None = None
        self.started = time.time()
        self.stopping = False
        self.process: Any = None
        self.output: serving.Output | None = None
        self.site: StaticSite | None = None

    def view(self) -> PreviewView:
        return PreviewView(
            id=self.id, project_id=self.project_id, title=self.title, folder=self.folder, kind=self.kind, command=self.command,
            state=self.state, url=self.url, window=self.window, sandbox=self.sandbox,  # type: ignore[arg-type]
            sandbox_code=self.sandbox_code, reason=self.reason, exit_code=self.exit_code, started=self.started,
        )  # fmt: skip


class PreviewService:
    def __init__(self, *, bus: EventBus | None = None, windows: Windows | None = None, wait: float = START_WAIT) -> None:
        self._bus = bus
        self._windows = windows
        self._wait = wait
        self._lock = threading.RLock()
        self._previews: dict[str, _Preview] = {}

    # -- asking ----------------------------------------------------------------------------------

    def views(self) -> list[dict[str, Any]]:
        with self._lock:
            return [p.view().model_dump(mode="json") for p in reversed(self._previews.values())]

    def of_project(self, project_id: str) -> PreviewView | None:
        """The project's newest preview (running or not)."""
        with self._lock:
            found = [p for p in self._previews.values() if p.project_id == project_id]
            return found[-1].view() if found else None

    def log(self, preview_id: str) -> str:
        with self._lock:
            preview = self._find(preview_id)
            source = preview.site if preview.site is not None else preview.output
        text = source.text() if source is not None else ""
        return text[-LOG_TAIL:]

    # -- starting and stopping --------------------------------------------------------------------

    def start(
        self, *, project_id: str, title: str, folder: Path, shown: str, kind: Kind, command: str = "",
        confinement: sandbox.Confinement | None = None, sandbox_code: str = "",
    ) -> PreviewView:  # fmt: skip
        """Starts the preview and returns at once (`starting`); the server is waited for on a thread of its own, and
        the state follows by event. A project that has a preview already has it stopped first."""
        command = command.strip()
        if kind == "command":
            if not command or len(command) > COMMAND_LENGTH or "\0" in command or "\n" in command:
                raise Refusal("a start command is one line", "preview.bad_command")
        elif kind != "static":
            raise Refusal("a preview is a static site or a command", "preview.bad_command")
        if not folder.is_dir():
            raise Refusal("the project's folder is not there", "preview.no_folder")
        if kind == "static" and not has_page(folder):
            raise Refusal("the folder has no index.html to show", "preview.no_page")
        with self._lock:
            for old in [p for p in self._previews.values() if p.project_id == project_id and p.state in ("starting", "running")]:
                self._stop(old)
            if sum(p.state in ("starting", "running") for p in self._previews.values()) >= MAX_PREVIEWS:
                raise Refusal("too many previews are running", "preview.too_many", limit=MAX_PREVIEWS)
            preview = _Preview(project_id, title, shown, kind, command, "on" if confinement else "off", sandbox_code)
            self._previews[preview.id] = preview
            self._tidy()
            self._changed()
            started = preview.view()  # as it is now: `starting`, before its thread moves it on
        threading.Thread(
            target=self._run, args=(preview, folder, confinement), name=f"meitapo-preview-{preview.id}", daemon=True
        ).start()
        return started

    def stop(self, preview_id: str) -> PreviewView:
        with self._lock:
            preview = self._find(preview_id)
            self._stop(preview)
            return preview.view()

    def reopen(self, preview_id: str) -> PreviewView:
        """Shows the window of a running preview again (it is brought to the front, or made anew)."""
        with self._lock:
            preview = self._find(preview_id)
            if preview.state != "running":
                raise Refusal("the preview is not running", "preview.not_running")
            self._show(preview)
            return preview.view()

    def forget(self, preview_id: str) -> None:
        """Takes a preview that is over out of the list."""
        with self._lock:
            preview = self._find(preview_id)
            if preview.state in ("starting", "running"):
                raise Refusal("the preview is still running", "preview.running")
            del self._previews[preview_id]
            self._changed()

    def stop_project(self, project_id: str) -> None:
        """The project is removed from the app: its preview ends with it."""
        with self._lock:
            for preview in [p for p in self._previews.values() if p.project_id == project_id]:
                self._stop(preview)

    def close(self) -> None:
        """The app ends: every preview with it."""
        with self._lock:
            for preview in list(self._previews.values()):
                self._stop(preview)

    # -- the work of one preview ----------------------------------------------------------------

    def _run(self, preview: _Preview, folder: Path, confinement: sandbox.Confinement | None) -> None:
        try:
            if preview.kind == "static":
                self._run_static(preview, folder)
            else:
                self._run_command(preview, folder, confinement)
        except Exception:  # a preview that cannot start is a failed one, never a dead thread that says nothing
            log.exception("the preview could not start")
            self._finish(preview, "failed", reason="spawn_failed")

    def _run_static(self, preview: _Preview, folder: Path) -> None:
        site = StaticSite(folder)
        port = site.start()
        with self._lock:
            if preview.stopping:
                site.stop()
                return
            preview.site = site
            preview.url = f"http://127.0.0.1:{port}/"
            preview.state = "running"
            self._show(preview)
            self._changed()

    def _run_command(self, preview: _Preview, folder: Path, confinement: sandbox.Confinement | None) -> None:
        port, busy = serving.free_port(), serving.busy_ports()
        env = dict(os.environ, PORT=str(port), PYTHONUNBUFFERED="1", NO_COLOR="1", BROWSER="none")
        tool_bin = _tool_bin(folder)
        if tool_bin is not None:
            env["PATH"] = f"{tool_bin}{os.pathsep}{env.get('PATH', '')}"
        try:
            process = serving.start(preview.command.replace("{port}", str(port)), folder, env, confinement, bound=True)
        except OSError:
            self._finish(preview, "failed", reason="spawn_failed")
            return
        output = serving.Output(process)
        with self._lock:
            preview.process, preview.output = process, output
            if preview.stopping:
                serving.stop(process)
                return
        served = serving.wait_for_server(process, output, port, busy, self._wait)
        if served is None:
            if preview.stopping:
                return
            exited = process.poll() is not None
            if not exited:
                serving.stop(process)
            self._finish(preview, "failed", reason="exited" if exited else "no_port", exit_code=process.poll() if exited else None)
            return
        host, served_port = served
        with self._lock:
            if preview.stopping:
                return
            preview.url = f"http://{'[::1]' if host == '::1' else '127.0.0.1'}:{served_port}/"
            preview.state = "running"
            self._show(preview)
            self._changed()
        process.wait()  # until it ends by itself or is stopped
        if not preview.stopping:
            self._finish(preview, "ended", exit_code=process.returncode)

    def _finish(self, preview: _Preview, state: State, reason: Reason = "", exit_code: int | None = None) -> None:
        with self._lock:
            if preview.stopping:
                return
            preview.state, preview.reason, preview.exit_code = state, reason, exit_code
            self._changed()

    # -- keeping it ------------------------------------------------------------------------------------

    def _stop(self, preview: _Preview) -> None:
        """Stops a preview that is starting or running: its server, what the server started, its window."""
        if preview.state not in ("starting", "running"):
            return
        preview.stopping = True
        preview.state = "stopped"
        if preview.process is not None:
            serving.stop(preview.process)
        if preview.site is not None:
            preview.site.stop()
        if self._windows is not None and preview.window:
            try:
                self._windows.close(preview.id)
            except Exception:
                log.exception("the preview's window could not be closed")
        preview.window = False
        self._changed()

    def _show(self, preview: _Preview) -> None:
        if self._windows is None:
            return
        try:
            self._windows.open(preview.id, preview.title, preview.url, lambda: self._window_closed(preview.id))
            preview.window = True
        except Exception:
            log.exception("the preview's window could not be opened")
            preview.window = False

    def _window_closed(self, preview_id: str) -> None:
        """The user closed the preview's window: that is the end of the preview."""
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is None or preview.state not in ("starting", "running"):
                return
            preview.window = False  # it is closed already
            self._stop(preview)

    def _find(self, preview_id: str) -> _Preview:
        found = self._previews.get(preview_id)
        if found is None:
            raise Refusal("there is no such preview", "preview.unknown")
        return found

    def _tidy(self) -> None:
        """Keeps the list short: the oldest previews that are over go."""
        over = [p for p in self._previews.values() if p.state not in ("starting", "running")]
        for old in over[: max(0, len(over) - 8)]:
            del self._previews[old.id]

    def _changed(self) -> None:
        if self._bus is not None:
            self._bus.publish("previews", previews=self.views())

