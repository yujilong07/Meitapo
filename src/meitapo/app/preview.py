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

The user does not have to type the command: it is the one that served the project before (a task's passing
trial run or a preview), one the project declares, or one the model reads out of its files (agent/launch.py,
decision 103).

What the server answers wrongly is noticed (app/faults.py): the sheet says it and offers a task that fixes it
(decision 105).

Errors the user sees are Refusals with codes the interface translates.
"""

from __future__ import annotations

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

from meitapo.agent import guard, launch, sandbox, serving, toolchains
from meitapo.agent.sandbox import Sample
from meitapo.agent.launch import COMMAND_LENGTH
from meitapo.app import faults
from meitapo.app.events import EventBus
from meitapo.errors import Refusal
from meitapo.secretfiles import is_secret

log = logging.getLogger(__name__)

Kind = Literal["static", "command"]
State = Literal["starting", "running", "failed", "ended", "stopped"]
Reason = Literal["", "exited", "no_port", "spawn_failed"]

START_WAIT = 60.0  # seconds a server gets to open its port: a slow laptop imports a framework slowly
MAX_PREVIEWS = 4
LOG_TAIL = 4000  # characters of a preview's output the sheet shows
INDEX_NAMES = ("index.html", "index.htm")
_LISTING_LIMIT = 2000  # names looked at when a folder's toolchain is guessed


class Suggestion(BaseModel):
    """What the sheet offers to start: the command that served the project before, else one the project declares
    (agent/launch.py), else its static site, else nothing (the sheet then asks the model)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["static", "command", "none"]
    command: str = ""  # for `command`
    entry: str = ""  # for `static`: the page that opens
    source: str = ""  # where the command is from: "worked", or the file that declares it
    risks: tuple[str, ...] = ()  # what the command does that the user should know of (agent/guard.py)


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
    samples: tuple[Sample, ...] = ()  # the secret files it runs with the sample of (decision 119)
    reason: Reason  # why it failed
    exit_code: int | None
    started: float


class Report(BaseModel):
    """What a fix of a preview is told about it (decision 105)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str  # "" for a static site
    folder: str  # as the user knows it
    reason: Reason  # why it failed, when it did
    exit_code: int | None
    faults: tuple[faults.Fault, ...]
    log: str  # the end of the output, without this computer's other paths


class Windows(Protocol):
    """The preview's native windows: the desktop app's (app/desktop.py); a run without a window has none."""

    def open(self, key: str, title: str, url: str, on_closed: Callable[[], None]) -> None: ...

    def close(self, key: str) -> None: ...


# -- what to offer -----------------------------------------------------------------------------


def suggest(folder: Path, worked: str = "") -> Suggestion:
    """The preview offered for a project: `worked` (the command that served it before), else the start command
    it declares, else its static site (an `index.html`)."""
    found = launch.Found(worked, "worked") if worked else launch.declared(folder)
    if found is not None:
        return Suggestion(kind="command", command=found.command, source=found.source, risks=guard.assess(found.command))
    for name in INDEX_NAMES:
        if (folder / name).is_file():
            return Suggestion(kind="static", entry=name)
    return Suggestion(kind="none")


def has_page(folder: Path) -> bool:
    """The folder has a page a static preview can show."""
    return any((folder / name).is_file() for name in INDEX_NAMES)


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


def _private(part: str) -> bool:
    """A name of a file or a folder the static site never serves: it starts with a dot or looks like a secret."""
    return part.startswith(".") or is_secret(part)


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
        if any(_private(part) for part in parts):
            return None
        try:
            real = self.root.joinpath(*parts).resolve()
            real.relative_to(self.root)  # a symlink that leads out is what it points to
        except (ValueError, OSError, RuntimeError):
            return None
        if real.is_dir():
            real = next((real / name for name in INDEX_NAMES if (real / name).is_file()), real)
        # The rule holds for where the request lands too: a link with a harmless name to `.git` or to `.env`.
        if not real.is_file() or any(_private(part) for part in real.relative_to(self.root).parts):
            return None
        return real


# -- the service -----------------------------------------------------------------------------------


class _Preview:
    """One preview as the service keeps it (mutable: the state the app works on)."""

    def __init__(
        self, project_id: str, title: str, folder: str, kind: Kind, command: str, sandbox_state: str, code: str, root: Path,
        samples: tuple[Sample, ...] = (),
    ) -> None:  # fmt: skip
        self.root = root
        self.samples = samples
        self.fault: faults.Fault | None = None  # what the start page showed wrong, when the app asked for it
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
            sandbox_code=self.sandbox_code, samples=self.samples, reason=self.reason, exit_code=self.exit_code, started=self.started,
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

    def view(self, preview_id: str) -> PreviewView:
        with self._lock:
            return self._find(preview_id).view()

    def of_project(self, project_id: str) -> PreviewView | None:
        """The project's newest preview (running or not)."""
        with self._lock:
            found = [p for p in self._previews.values() if p.project_id == project_id]
            return found[-1].view() if found else None

    def log(self, preview_id: str) -> str:
        return self._said(preview_id)[1][-LOG_TAIL:]

    def faults(self, preview_id: str) -> list[faults.Fault]:
        """What the preview's server answered wrongly: on the start page, then in its output."""
        preview, text = self._said(preview_id)
        return faults.from_output(text, preview.fault)

    def report(self, preview_id: str) -> Report:
        """The faults with what the server answered, and the end of its output, for a task that fixes them.
        A page it answered wrongly is asked for again (GET only) to read the answer."""
        preview, text = self._said(preview_id)
        found = faults.from_output(text, preview.fault)
        if preview.state == "running":
            found = [
                (faults.probe(preview.url, f.path) or f) if f.method == "GET" and not f.answer else f for f in found
            ]  # fmt: skip
        found = [f.model_copy(update={"answer": faults.tidy(f.answer, preview.root)}) for f in found]
        return Report(
            command=preview.command, folder=preview.folder, reason=preview.reason, exit_code=preview.exit_code,
            faults=tuple(found), log=faults.tidy(text, preview.root),
        )  # fmt: skip

    def _said(self, preview_id: str) -> tuple[_Preview, str]:
        """A preview and what its server (or Meitapo's own site) has printed."""
        with self._lock:
            preview = self._find(preview_id)
            source = preview.site if preview.site is not None else preview.output
        return preview, source.text() if source is not None else ""

    # -- starting and stopping --------------------------------------------------------------------
    # What ends a server (a signal, a wait of seconds for a server that ignores it) and what opens or closes a window
    # (the window's thread answers) is never done while the lock is held: the interface's reads (the list, the
    # sheet) take the lock, and a wait there would freeze the app. `_halt` marks under the lock and returns what
    # is left to do; the caller does it after the lock is let go.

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
        ends: list[Callable[[], None]] = []
        try:
            with self._lock:
                for old in [p for p in self._previews.values() if p.project_id == project_id and p.state in ("starting", "running")]:
                    ends.append(self._halt(old))
                if sum(p.state in ("starting", "running") for p in self._previews.values()) >= MAX_PREVIEWS:
                    raise Refusal("too many previews are running", "preview.too_many", limit=MAX_PREVIEWS)
                masks = tuple(sandbox.samples(confinement, folder)) if kind == "command" else ()
                preview = _Preview(project_id, title, shown, kind, command, "on" if confinement else "off", sandbox_code, folder, masks)
                self._previews[preview.id] = preview
                self._tidy()
                self._changed()
                started = preview.view()  # as it is now: `starting`, before its thread moves it on
        finally:
            for end in ends:
                end()
        threading.Thread(
            target=self._run, args=(preview, folder, confinement), name=f"meitapo-preview-{preview.id}", daemon=True
        ).start()
        return started

    def stop(self, preview_id: str) -> PreviewView:
        with self._lock:
            preview = self._find(preview_id)
            end = self._halt(preview)
            view = preview.view()
        end()
        return view

    def reopen(self, preview_id: str) -> PreviewView:
        """Shows the window of a running preview again (it is brought to the front, or made anew)."""
        with self._lock:
            preview = self._find(preview_id)
            if preview.state != "running":
                raise Refusal("the preview is not running", "preview.not_running")
        return self._adopt_window(preview, self._open_window(preview))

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
            ends = [self._halt(p) for p in self._previews.values() if p.project_id == project_id]
        for end in ends:
            end()

    def close(self) -> None:
        """The app ends: every preview with it (the servers are ended at the same time: one that ignores the
        signal should not make the app wait for each of them in turn)."""
        with self._lock:
            ends = [self._halt(p) for p in self._previews.values()]
        threads = [threading.Thread(target=end, daemon=True) for end in ends]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)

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
            stopped = preview.stopping
            if not stopped:
                preview.site = site
                preview.url = f"http://127.0.0.1:{port}/"
        if stopped:
            site.stop()
            return
        self._go_live(preview)

    def _run_command(self, preview: _Preview, folder: Path, confinement: sandbox.Confinement | None) -> None:
        port, busy = serving.free_port(), serving.busy_ports()
        env = dict(os.environ, PORT=str(port), PYTHONUNBUFFERED="1", NO_COLOR="1", BROWSER="none")
        try:
            process = serving.start(
                preview.command.replace("{port}", str(port)), folder, env, confinement, bound=True, tool_bin=_tool_bin(folder)
            )
        except OSError:
            self._finish(preview, "failed", reason="spawn_failed")
            return
        output = serving.Output(process)
        with self._lock:
            preview.process, preview.output = process, output
            stopped = preview.stopping
        if stopped:
            serving.stop(process)
            return
        try:
            self._serve(preview, process, output, port, busy)
        except Exception:  # whatever went wrong, the server that was started is not left running unseen
            serving.stop(process)
            raise

    def _serve(self, preview: _Preview, process: Any, output: serving.Output, port: int, busy: set[int]) -> None:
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
        self._go_live(preview)
        process.wait()  # until it ends by itself or is stopped
        if not preview.stopping:
            self._finish(preview, "ended", exit_code=process.returncode)

    def _go_live(self, preview: _Preview) -> None:
        """The server answers: the window opens (with no lock held) and then the preview is running."""
        shown = self._open_window(preview)
        with self._lock:
            stale = preview.stopping
            if not stale:
                preview.state, preview.window = "running", shown
                self._changed()
        if stale:
            if shown:  # stopped while its window was opening
                self._close_window(preview.id)
            return
        preview.fault = faults.probe(preview.url)  # the start page, as the window shows it

    def _finish(self, preview: _Preview, state: State, reason: Reason = "", exit_code: int | None = None) -> None:
        """The preview is over by itself (it failed, or the server ended): its window has nothing to show any more."""
        with self._lock:
            if preview.stopping:
                return
            had_window = preview.window
            preview.state, preview.reason, preview.exit_code, preview.window = state, reason, exit_code, False
            self._changed()
        if had_window:
            self._close_window(preview.id)

    # -- keeping it ------------------------------------------------------------------------------------

    def _halt(self, preview: _Preview) -> Callable[[], None]:
        """Under the lock: a preview that is starting or running is marked stopped. Returns what ends its server,
        its site and its window, to be done once the lock is let go."""
        if preview.state not in ("starting", "running"):
            return _nothing
        preview.stopping = True
        preview.state = "stopped"
        process, site, had_window = preview.process, preview.site, preview.window
        preview.window = False
        self._changed()

        def end() -> None:
            if process is not None:
                serving.stop(process)
            if site is not None:
                site.stop()
            if had_window:
                self._close_window(preview.id)

        return end

    def _open_window(self, preview: _Preview) -> bool:
        """Asks for the preview's window (no lock held: the window's thread answers). False: there is none."""
        if self._windows is None:
            return False
        try:
            self._windows.open(preview.id, preview.title, preview.url, lambda: self._window_closed(preview.id))
        except Exception:
            log.exception("the preview's window could not be opened")
            return False
        return True

    def _adopt_window(self, preview: _Preview, shown: bool) -> PreviewView:
        with self._lock:
            stale = preview.stopping
            if not stale:
                preview.window = shown
                self._changed()
            view = preview.view()
        if stale and shown:
            self._close_window(preview.id)
        return view

    def _close_window(self, preview_id: str) -> None:
        if self._windows is None:
            return
        try:
            self._windows.close(preview_id)
        except Exception:
            log.exception("the preview's window could not be closed")

    def _window_closed(self, preview_id: str) -> None:
        """The user closed the preview's window: that is the end of the preview."""
        with self._lock:
            preview = self._previews.get(preview_id)
            if preview is None or preview.state not in ("starting", "running"):
                return
            preview.window = False  # it is closed already
            end = self._halt(preview)
        end()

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


def _nothing() -> None:
    return None
