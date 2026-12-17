"""The preview of what the model built (app/preview.py, agent/serving.py, decision 101): what a project offers to
start, the static site and what it refuses to serve, and the service that starts, shows and stops a preview.
The servers are real (a Python one started as a command, the static one over HTTP on 127.0.0.1); the window is a
fake that records what it was asked. Nothing leaves the machine."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from meitapo.agent import sandbox, serving
from meitapo.agent.workspace import Policy
from meitapo.app import preview
from meitapo.app.events import EventBus
from meitapo.errors import Refusal

# Captured before conftest replaces the probe with a "missing" one for the tests.
REAL_PROBE = sandbox.probe
WORKS = REAL_PROBE().program is not None
needs_bubblewrap = pytest.mark.skipif(not WORKS, reason="bubblewrap cannot make a sandbox on this machine")


# -- what a project offers ----------------------------------------------------------------------


def test_a_procfile_web_process_is_the_start_command(tmp_path: Path):
    (tmp_path / "Procfile").write_text("worker: python jobs.py\nweb: gunicorn app:app --bind 0.0.0.0:$PORT\n")
    (tmp_path / "index.html").write_text("<p>x</p>")
    found = preview.suggest(tmp_path)
    assert (found.kind, found.command, found.source) == ("command", "gunicorn app:app --bind 127.0.0.1:$PORT", "Procfile")


@pytest.mark.parametrize(
    ("scripts", "command"),
    [({"start": "node server.js", "dev": "vite"}, "npm start"), ({"dev": "vite"}, "npm run dev"), ({"build": "vite build", "test": "jest"}, "")],
)
def test_package_json_offers_its_start_or_dev_script(tmp_path: Path, scripts: dict[str, str], command: str):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": scripts}))
    found = preview.suggest(tmp_path)
    assert found.command == command and found.kind == ("command" if command else "none")


def test_a_procfile_command_that_is_too_long_is_offered_whole_not_cut(tmp_path: Path):
    long = "python3 app.py " + "--flag " * 200
    (tmp_path / "Procfile").write_text(f"web: {long}\n")
    found = preview.suggest(tmp_path)
    assert found.command == long.strip() and len(found.command) > preview.COMMAND_LENGTH  # start refuses it, by its code


def test_a_folder_with_a_page_and_no_start_is_a_static_site(tmp_path: Path):
    (tmp_path / "index.html").write_text("<p>x</p>")
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "jest"}}))
    assert preview.suggest(tmp_path) == preview.Suggestion(kind="static", entry="index.html")


@pytest.mark.parametrize("text", ["", "{", "[]", '{"scripts": 3}', '{"scripts": {"start": 5}}', '{"scripts": {"start": "  "}}'])
def test_a_package_json_that_says_nothing_usable_offers_nothing(tmp_path: Path, text: str):
    (tmp_path / "package.json").write_text(text)
    assert preview.suggest(tmp_path).kind == "none"


def test_a_folder_with_nothing_to_show_offers_nothing(tmp_path: Path):
    (tmp_path / "notes.md").write_text("x")
    assert preview.suggest(tmp_path).kind == "none" and preview.suggest(tmp_path / "gone").kind == "none"


def test_the_projects_own_bin_folder_comes_first_on_the_path(tmp_path: Path):
    (tmp_path / "package.json").write_text("{}")
    assert preview._tool_bin(tmp_path) is None  # no node_modules/.bin yet
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    assert preview._tool_bin(tmp_path) == tmp_path / "node_modules" / ".bin"


# -- the static site -----------------------------------------------------------------------------


@pytest.fixture
def site_root(tmp_path: Path) -> Path:
    root = tmp_path / "site"
    (root / "css").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "index.html").write_text("<h1>hello</h1>")
    (root / "css" / "app.css").write_text("body { color: red }")
    (root / "docs" / "index.htm").write_text("docs")
    (root / "notes.txt").write_text("notes")
    (root / ".env").write_text("TOKEN=1")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("[core]")
    (root / "secrets.json").write_text("{}")
    (root / "id_rsa").write_text("KEY")
    (root / "credentials").mkdir()
    (root / "credentials" / "info.txt").write_text("a harmless file in a folder named like a secret")
    (root / "empty").mkdir()
    (tmp_path / "outside.txt").write_text("OUTSIDE")
    (root / "leak").symlink_to(tmp_path / "outside.txt")
    (root / "inside").symlink_to(root / "notes.txt")
    (root / "innocent").symlink_to(root / ".env")  # a harmless name for a secret's file
    (root / "g").symlink_to(root / ".git")  # a harmless name for a folder that starts with a dot
    (root / "cfg").symlink_to(root / ".git" / "config")
    (root / "cred").symlink_to(root / "credentials")
    return root


LOCAL = "127.0.0.1:5000"


@pytest.mark.parametrize(
    ("target", "served"),
    [
        ("/", "index.html"), ("/index.html", "index.html"), ("/css/app.css", "css/app.css"), ("/docs/", "docs/index.htm"),
        ("/docs", "docs/index.htm"), ("/notes.txt?v=2#top", "notes.txt"), ("/css//app.css", "css/app.css"),
        ("/inside", "notes.txt"),  # a link that stays in the folder
    ],
)
def test_the_files_of_the_folder_are_served(site_root: Path, target: str, served: str):
    assert preview.StaticSite(site_root).find(target, LOCAL) == (site_root / served).resolve()


@pytest.mark.parametrize(
    "target",
    [
        "/.env", "/.git/config", "/secrets.json", "/id_rsa", "/%2eenv", "/.git/", "/css/.hidden",  # dot files and secrets
        "/credentials/info.txt",  # nothing under a folder that is named like a secret either
        "/../outside.txt", "/%2e%2e/outside.txt", "/css/../../outside.txt", "/..%2foutside.txt", "/leak", "/innocent", "/g/config", "/g/", "/cfg", "/cred/info.txt",  # out of the folder, or a secret in it
        "/empty", "/empty/", "/missing.html", "/css/", "",  # nothing to show: no listing
        "/a\\b", "/a%00b", "/%5c..%5coutside.txt",  # a backslash or a NUL is no part of a name here
    ],
)
def test_what_is_not_the_sites_to_show_is_not_served(site_root: Path, target: str):
    assert preview.StaticSite(site_root).find(target, LOCAL) is None


@pytest.mark.parametrize("host", ["evil.example", "evil.example:5000", "127.0.0.1.evil.example", "", "10.0.0.5:80", "[::2]:80"])
def test_a_request_for_another_host_name_is_not_served(site_root: Path, host: str):
    assert preview.StaticSite(site_root).find("/", host) is None


@pytest.mark.parametrize("host", ["127.0.0.1:5000", "localhost:5000", "[::1]:5000", "LOCALHOST:1"])
def test_the_names_of_this_computer_are_served(site_root: Path, host: str):
    assert preview.StaticSite(site_root).find("/", host) is not None


def test_a_static_site_answers_over_http_and_only_with_what_it_may(site_root: Path):
    site = preview.StaticSite(site_root)
    port = site.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{port}", trust_env=False) as client:
            page = client.get("/")
            assert (page.status_code, page.text, page.headers["content-type"]) == (200, "<h1>hello</h1>", "text/html; charset=utf-8")
            assert page.headers["cache-control"] == "no-store" and page.headers["x-content-type-options"] == "nosniff"
            assert client.get("/css/app.css").headers["content-type"].startswith("text/css")
            assert client.head("/").content == b"" and client.head("/").headers["content-length"] == "14"
            for path in ("/.env", "/.git/config", "/secrets.json", "/leak", "/nope", "/css/"):
                assert client.get(path).status_code == 404, path
            assert client.get("/", headers={"Host": "evil.example"}).status_code == 404
            assert client.post("/", content=b"x").status_code >= 400  # nothing but GET and HEAD
        assert any("GET /.env 404" in line for line in site.text().splitlines())  # the log says what was refused
    finally:
        site.stop()
    with pytest.raises(httpx.TransportError), httpx.Client(trust_env=False) as client:
        client.get(f"http://127.0.0.1:{port}/", timeout=2)  # stopped: nobody answers


def test_the_static_site_listens_on_the_loopback_only(site_root: Path):
    site = preview.StaticSite(site_root)
    port = site.start()
    try:
        assert site._server is not None and site._server.server_address[0] == "127.0.0.1" and port > 0
    finally:
        site.stop()


# -- the service ---------------------------------------------------------------------------------


class Windows:
    """The windows as the service sees them: what it was asked to open and close, and the user's close."""

    def __init__(self) -> None:
        self.opened: list[tuple[str, str, str]] = []
        self.closed: list[str] = []
        self.callbacks: dict[str, Callable[[], None]] = {}
        self.fail = False

    def open(self, key: str, title: str, url: str, on_closed: Callable[[], None]) -> None:
        if self.fail:
            raise RuntimeError("no display")
        self.opened.append((key, title, url))
        self.callbacks[key] = on_closed

    def close(self, key: str) -> None:
        self.closed.append(key)


class Bus(EventBus):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[list[dict[str, Any]]] = []

    def publish(self, kind: str, **data: Any) -> None:
        if kind == "previews":
            self.seen.append(data["previews"])


@pytest.fixture
def service() -> Iterator[tuple[preview.PreviewService, Windows, Bus]]:
    windows, bus = Windows(), Bus()
    svc = preview.PreviewService(bus=bus, windows=windows, wait=8.0)
    yield svc, windows, bus
    svc.close()


def until(check: Callable[[], bool], seconds: float = 12.0) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("did not happen in time")


def state_of(svc: preview.PreviewService, project: str = "p1") -> str:
    found = svc.of_project(project)
    return found.state if found else "none"


def static_project(tmp_path: Path, name: str = "shop") -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "index.html").write_text("<h1>shop</h1>")
    return folder


def start_static(svc: preview.PreviewService, folder: Path, project: str = "p1") -> preview.PreviewView:
    return svc.start(project_id=project, title="Shop", folder=folder, shown=f"~/{folder.name}", kind="static")


SERVER = """
import http.server, os, threading
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"served by the project"
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        if self.path == "/quit":  # the project ends by itself, once it has answered
            threading.Thread(target=self.server.shutdown).start()
    def log_message(self, *a): pass
print("listening", flush=True)
http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""


PYTHON = shlex.quote(sys.executable)  # the path may hold spaces


def command_project(tmp_path: Path, script: str = SERVER, name: str = "api") -> Path:
    folder = tmp_path / name
    folder.mkdir()
    (folder / "server.py").write_text(script)
    return folder


def start_command(svc: preview.PreviewService, folder: Path, command: str = "", project: str = "p1", **kwargs: Any) -> preview.PreviewView:
    return svc.start(
        project_id=project, title="Api", folder=folder, shown=f"~/{folder.name}", kind="command",
        command=command or f"{PYTHON} server.py", **kwargs,
    )  # fmt: skip


def test_a_static_preview_starts_serves_and_opens_its_window(service, tmp_path: Path):
    svc, windows, bus = service
    started = start_static(svc, static_project(tmp_path))
    assert (started.state, started.kind, started.sandbox, started.command, started.folder) == ("starting", "static", "none", "", "~/shop")
    until(lambda: state_of(svc) == "running")
    view = svc.of_project("p1")
    assert view is not None and view.url.startswith("http://127.0.0.1:") and view.window is True
    assert windows.opened == [(view.id, "Shop", view.url)]
    assert httpx.get(view.url, trust_env=False).text == "<h1>shop</h1>"
    assert "GET / 200" in svc.log(view.id)
    assert bus.seen and bus.seen[-1][0]["state"] == "running" and "process" not in bus.seen[-1][0]


def test_stopping_a_preview_ends_its_server_and_closes_its_window(service, tmp_path: Path):
    svc, windows, _ = service
    start_static(svc, static_project(tmp_path))
    until(lambda: state_of(svc) == "running")
    view = svc.of_project("p1")
    assert view is not None
    assert svc.stop(view.id).state == "stopped"
    assert windows.closed == [view.id] and svc.of_project("p1").window is False  # type: ignore[union-attr]
    with pytest.raises(httpx.TransportError):
        httpx.get(view.url, trust_env=False, timeout=2)


def test_closing_the_window_is_the_end_of_the_preview(service, tmp_path: Path):
    svc, windows, _ = service
    start_static(svc, static_project(tmp_path))
    until(lambda: state_of(svc) == "running")
    view = svc.of_project("p1")
    assert view is not None
    windows.callbacks[view.id]()  # the user closed it
    assert state_of(svc) == "stopped" and windows.closed == []  # the window is gone already: it is not closed again
    with pytest.raises(httpx.TransportError):
        httpx.get(view.url, trust_env=False, timeout=2)


def test_a_new_preview_of_the_same_project_replaces_the_old_one(service, tmp_path: Path):
    svc, windows, _ = service
    first = start_static(svc, static_project(tmp_path))
    until(lambda: state_of(svc) == "running")
    old_url = svc.of_project("p1").url  # type: ignore[union-attr]
    start_static(svc, static_project(tmp_path, "shop2"))
    until(lambda: state_of(svc) == "running" and svc.views()[0]["state"] == "running")
    assert windows.closed == [first.id]
    with pytest.raises(httpx.TransportError):
        httpx.get(old_url, trust_env=False, timeout=2)
    assert [v["state"] for v in svc.views()] == ["running", "stopped"]


def test_only_a_few_previews_run_at_once(service, tmp_path: Path):
    svc, _, _ = service
    for number in range(preview.MAX_PREVIEWS):
        start_static(svc, static_project(tmp_path, f"s{number}"), project=f"p{number}")
    with pytest.raises(Refusal) as refused:
        start_static(svc, static_project(tmp_path, "one-more"), project="other")
    assert refused.value.code == "preview.too_many" and refused.value.params == {"limit": str(preview.MAX_PREVIEWS)}
    assert len(svc.views()) == preview.MAX_PREVIEWS


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"kind": "command", "command": ""}, "preview.bad_command"),
        ({"kind": "command", "command": "   "}, "preview.bad_command"),
        ({"kind": "command", "command": "a\nb"}, "preview.bad_command"),
        ({"kind": "command", "command": "a\0b"}, "preview.bad_command"),
        ({"kind": "command", "command": "x" * (preview.COMMAND_LENGTH + 1)}, "preview.bad_command"),
        ({"kind": "other"}, "preview.bad_command"),
    ],
)
def test_what_cannot_be_started_is_refused_before_anything_runs(service, tmp_path: Path, kwargs: dict[str, str], code: str):
    svc, _, _ = service
    with pytest.raises(Refusal) as refused:
        svc.start(project_id="p1", title="t", folder=static_project(tmp_path), shown="~/shop", **kwargs)  # type: ignore[arg-type]
    assert refused.value.code == code and svc.views() == []


def test_a_folder_that_is_gone_or_has_no_page_is_refused(service, tmp_path: Path):
    svc, _, _ = service
    with pytest.raises(Refusal) as gone:
        start_static(svc, tmp_path / "gone")
    (tmp_path / "bare").mkdir()
    with pytest.raises(Refusal) as bare:
        start_static(svc, tmp_path / "bare")
    assert (gone.value.code, bare.value.code) == ("preview.no_folder", "preview.no_page") and svc.views() == []


def test_a_window_that_cannot_open_leaves_the_preview_running_with_its_address(service, tmp_path: Path):
    svc, windows, _ = service
    windows.fail = True
    start_static(svc, static_project(tmp_path))
    until(lambda: state_of(svc) == "running")
    view = svc.of_project("p1")
    assert view is not None and view.window is False and view.url  # the address is the way in
    assert httpx.get(view.url, trust_env=False).status_code == 200


def test_a_run_without_windows_still_serves(tmp_path: Path):
    svc = preview.PreviewService(bus=Bus(), windows=None)
    try:
        start_static(svc, static_project(tmp_path))
        until(lambda: state_of(svc) == "running")
        assert svc.of_project("p1").window is False  # type: ignore[union-attr]
        with pytest.raises(Refusal):
            svc.stop("nope")
    finally:
        svc.close()


def test_reopen_shows_the_window_of_a_running_preview_only(service, tmp_path: Path):
    svc, windows, _ = service
    started = start_static(svc, static_project(tmp_path))
    until(lambda: state_of(svc) == "running")
    svc.reopen(started.id)
    assert len(windows.opened) == 2
    svc.stop(started.id)
    with pytest.raises(Refusal) as refused:
        svc.reopen(started.id)
    assert refused.value.code == "preview.not_running"


def test_a_preview_that_is_over_can_be_forgotten_and_one_that_runs_cannot(service, tmp_path: Path):
    svc, _, _ = service
    started = start_static(svc, static_project(tmp_path))
    until(lambda: state_of(svc) == "running")
    with pytest.raises(Refusal) as refused:
        svc.forget(started.id)
    assert refused.value.code == "preview.running"
    svc.stop(started.id)
    svc.forget(started.id)
    assert svc.views() == []
    with pytest.raises(Refusal) as unknown:
        svc.forget(started.id)
    assert unknown.value.code == "preview.unknown"


# -- a start command -------------------------------------------------------------------------------


def test_a_command_is_started_in_the_folder_found_by_its_port_and_shown(service, tmp_path: Path):
    svc, windows, _ = service
    started = start_command(svc, command_project(tmp_path))
    assert (started.state, started.kind, started.command, started.sandbox) == ("starting", "command", f"{PYTHON} server.py", "off")
    until(lambda: state_of(svc) == "running", 20)
    view = svc.of_project("p1")
    assert view is not None and httpx.get(view.url, trust_env=False).text == "served by the project"
    assert windows.opened == [(view.id, "Api", view.url)]
    assert "listening" in svc.log(view.id)


def test_the_port_is_named_in_the_environment_and_in_the_command(service, tmp_path: Path):
    svc, _, _ = service
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "index.html").write_text("plain")
    start_command(svc, folder, command=f"{PYTHON} -m http.server {{port}} --bind 127.0.0.1")
    until(lambda: state_of(svc) == "running", 20)
    assert httpx.get(svc.of_project("p1").url, trust_env=False).text == "plain"  # type: ignore[union-attr]


def test_stopping_a_command_ends_it_and_what_it_started(service, tmp_path: Path):
    svc, _, _ = service
    script = (
        "import os, subprocess, sys\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
        "open('child.pid', 'w').write(str(child.pid))\n" + SERVER
    )
    folder = command_project(tmp_path, script)
    started = start_command(svc, folder)
    until(lambda: state_of(svc) == "running", 20)
    child = int((folder / "child.pid").read_text())
    os.kill(child, 0)  # alive
    svc.stop(started.id)
    until(lambda: not _alive(child))
    assert state_of(svc) == "stopped"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a zombie of ours is gone for this purpose
        return "Z" not in Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]
    except OSError:
        return False


def test_a_command_that_ends_at_once_is_a_failed_preview_with_its_exit_code_and_output(service, tmp_path: Path):
    svc, windows, _ = service
    folder = command_project(tmp_path, "import sys\nprint('boom: no module named app', file=sys.stderr)\nsys.exit(3)\n")
    started = start_command(svc, folder)
    until(lambda: state_of(svc) == "failed", 20)
    view = svc.of_project("p1")
    assert view is not None and (view.reason, view.exit_code, view.url, view.window) == ("exited", 3, "", False)
    assert "boom: no module named app" in svc.log(started.id) and windows.opened == []


def test_a_command_that_keeps_running_without_a_port_is_stopped_and_said_so(tmp_path: Path):
    svc = preview.PreviewService(bus=Bus(), windows=Windows(), wait=1.5)
    try:
        folder = command_project(tmp_path, "import time\nprint('thinking')\ntime.sleep(600)\n")
        start_command(svc, folder)
        until(lambda: state_of(svc) == "failed", 20)
        view = svc.of_project("p1")
        assert view is not None and view.reason == "no_port" and view.exit_code is None
        pid_dead = svc._previews[view.id].process.poll() is not None
        assert pid_dead  # not left running
    finally:
        svc.close()


def test_a_server_that_stops_by_itself_is_an_ended_preview(service, tmp_path: Path):
    svc, _, _ = service
    start_command(svc, command_project(tmp_path))
    until(lambda: state_of(svc) == "running", 20)
    with contextlib.suppress(httpx.TransportError):  # it may end before the answer is read: that is the point
        httpx.get(svc.of_project("p1").url + "quit", trust_env=False)  # type: ignore[union-attr]
    until(lambda: state_of(svc) == "ended", 20)
    assert svc.of_project("p1").exit_code == 0  # type: ignore[union-attr]


def test_a_command_that_cannot_be_started_is_a_failed_preview(service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc, _, _ = service

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise OSError("no such program")

    monkeypatch.setattr(serving, "start", refuse)
    start_command(svc, command_project(tmp_path))
    until(lambda: state_of(svc) == "failed")
    assert svc.of_project("p1").reason == "spawn_failed"  # type: ignore[union-attr]


def test_the_process_of_a_preview_lives_and_ends_with_the_app(service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc, _, _ = service
    asked: list[dict[str, Any]] = []
    real = serving.start

    def spy(*args: Any, **kwargs: Any) -> Any:
        asked.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(serving, "start", spy)
    start_command(svc, command_project(tmp_path))
    until(lambda: state_of(svc) == "running", 20)
    assert [call["bound"] for call in asked] == [True]  # a thread that ends must not take the server with it, nor the app leave it behind


def _join_thread_of(preview_id: str) -> None:
    for thread in threading.enumerate():
        if thread.name == f"meitapo-preview-{preview_id}":
            thread.join(10)


def test_a_static_preview_stopped_before_its_site_is_up_leaves_no_site_and_no_window(service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc, windows, _ = service
    reached, go, ports = threading.Event(), threading.Event(), []
    real_start = preview.StaticSite.start

    def slow(self: preview.StaticSite) -> int:
        ports.append(real_start(self))
        reached.set()
        go.wait(10)
        return ports[0]

    monkeypatch.setattr(preview.StaticSite, "start", slow)
    started = start_static(svc, static_project(tmp_path))
    assert reached.wait(10)
    svc.stop(started.id)  # the site is listening, the service does not know it yet
    go.set()
    _join_thread_of(started.id)
    assert state_of(svc) == "stopped" and windows.opened == []
    with pytest.raises(httpx.TransportError):
        httpx.get(f"http://127.0.0.1:{ports[0]}/", trust_env=False, timeout=2)  # nobody is left listening


def test_a_failure_that_comes_after_the_user_stopped_does_not_change_what_the_user_sees(service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc, _, _ = service
    reached, go = threading.Event(), threading.Event()

    def late_failure(*args: Any, **kwargs: Any) -> None:
        reached.set()
        go.wait(10)
        raise OSError("too late")

    monkeypatch.setattr(serving, "start", late_failure)
    started = start_command(svc, command_project(tmp_path))
    assert reached.wait(10)
    svc.stop(started.id)
    go.set()
    _join_thread_of(started.id)
    view = svc.of_project("p1")
    assert view is not None and (view.state, view.reason) == ("stopped", "")


def test_a_project_that_goes_takes_its_preview_with_it(service, tmp_path: Path):
    svc, windows, _ = service
    started = start_static(svc, static_project(tmp_path))
    start_static(svc, static_project(tmp_path, "other"), project="p2")
    until(lambda: state_of(svc) == "running" and state_of(svc, "p2") == "running")
    svc.stop_project("p1")
    assert (state_of(svc), state_of(svc, "p2")) == ("stopped", "running") and windows.closed == [started.id]


def test_a_server_that_names_a_port_no_port_can_be_is_still_found_by_its_own(service, tmp_path: Path):
    svc, _, _ = service
    script = "print('listening on port 70000', flush=True)\n" + SERVER
    start_command(svc, command_project(tmp_path, script))
    until(lambda: state_of(svc) == "running", 20)
    assert httpx.get(svc.of_project("p1").url, trust_env=False).text == "served by the project"  # type: ignore[union-attr]


def test_whatever_goes_wrong_after_the_start_the_process_is_not_left_running(service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc, _, _ = service
    spawned: list[Any] = []
    real = serving.start

    def remember(*args: Any, **kwargs: Any) -> Any:
        spawned.append(real(*args, **kwargs))
        return spawned[-1]

    def break_waiting(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("the wait broke")

    monkeypatch.setattr(serving, "start", remember)
    monkeypatch.setattr(serving, "wait_for_server", break_waiting)
    start_command(svc, command_project(tmp_path))
    until(lambda: state_of(svc) == "failed", 20)
    until(lambda: spawned[0].poll() is not None, 10)  # the server that was started is ended, though the preview failed


def test_a_server_that_ends_by_itself_takes_its_window_with_it(service, tmp_path: Path):
    svc, windows, _ = service
    started = start_command(svc, command_project(tmp_path))
    until(lambda: state_of(svc) == "running", 20)
    with contextlib.suppress(httpx.TransportError):
        httpx.get(svc.of_project("p1").url + "quit", trust_env=False)  # type: ignore[union-attr]
    until(lambda: state_of(svc) == "ended", 20)
    assert windows.closed == [started.id] and svc.of_project("p1").window is False  # type: ignore[union-attr]


def test_the_user_closing_the_window_does_not_keep_the_interface_waiting_either(service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    svc, windows, _ = service
    started = start_command(svc, command_project(tmp_path))
    until(lambda: state_of(svc) == "running", 20)
    inside, go, real = threading.Event(), threading.Event(), serving.stop

    def slow_stop(process: Any) -> None:
        inside.set()
        go.wait(10)
        real(process)

    monkeypatch.setattr(serving, "stop", slow_stop)
    closer = threading.Thread(target=windows.callbacks[started.id])
    closer.start()
    assert inside.wait(10)
    reads = threading.Thread(target=lambda: (svc.views(), svc.of_project("p1")))
    reads.start()
    reads.join(3)
    answered = not reads.is_alive()
    go.set()
    closer.join(10)
    assert answered and state_of(svc) == "stopped"


def test_a_preview_stopped_while_its_window_is_opening_does_not_keep_the_window(service, tmp_path: Path):
    svc, windows, _ = service
    inside, go = threading.Event(), threading.Event()
    real_open = windows.open

    def slow_open(*args: Any, **kwargs: Any) -> None:
        inside.set()
        go.wait(10)
        real_open(*args, **kwargs)

    windows.open = slow_open  # type: ignore[method-assign]
    started = start_static(svc, static_project(tmp_path))
    assert inside.wait(10)
    assert svc.stop(started.id).state == "stopped"  # the window is being made, the preview is stopped
    go.set()
    _join_thread_of(started.id)
    assert windows.closed == [started.id] and state_of(svc) == "stopped" and svc.of_project("p1").window is False  # type: ignore[union-attr]


def test_a_window_shown_again_for_a_preview_that_was_stopped_meanwhile_is_closed(service, tmp_path: Path):
    svc, windows, _ = service
    started = start_static(svc, static_project(tmp_path))
    until(lambda: state_of(svc) == "running")
    inside, go = threading.Event(), threading.Event()
    real_open = windows.open

    def slow_open(*args: Any, **kwargs: Any) -> None:
        inside.set()
        go.wait(10)
        real_open(*args, **kwargs)

    windows.open = slow_open  # type: ignore[method-assign]
    shower = threading.Thread(target=svc.reopen, args=(started.id,))
    shower.start()
    assert inside.wait(10)
    svc.stop(started.id)
    go.set()
    shower.join(10)
    assert windows.closed == [started.id, started.id] and svc.of_project("p1").window is False  # type: ignore[union-attr]


def test_a_failed_start_leaves_no_window_to_close(service, tmp_path: Path):
    svc, windows, _ = service
    start_command(svc, command_project(tmp_path, "import sys\nsys.exit(2)\n"))
    until(lambda: state_of(svc) == "failed", 20)
    assert windows.opened == [] and windows.closed == []


def test_the_interface_is_not_kept_waiting_while_a_server_takes_its_time_to_stop(service, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """The reads the interface makes (the list, the sheet) take the service's lock: a server that ignores SIGTERM
    must not hold them for the seconds it takes to be killed."""
    svc, _, _ = service
    started = start_command(svc, command_project(tmp_path))
    until(lambda: state_of(svc) == "running", 20)
    inside, go, real = threading.Event(), threading.Event(), serving.stop

    def slow_stop(process: Any) -> None:
        inside.set()
        go.wait(10)
        real(process)

    monkeypatch.setattr(serving, "stop", slow_stop)
    stopper = threading.Thread(target=svc.stop, args=(started.id,))
    stopper.start()
    assert inside.wait(10)
    reads = threading.Thread(target=lambda: (svc.views(), svc.of_project("p1"), svc.log(started.id)))
    reads.start()
    reads.join(3)
    answered = not reads.is_alive()
    go.set()
    stopper.join(10)
    assert answered  # the reads came back while the server was still being ended
    assert state_of(svc) == "stopped"


def test_a_preview_stopped_while_it_starts_never_shows_a_window(service, tmp_path: Path):
    svc, windows, _ = service
    folder = command_project(tmp_path, "import time\ntime.sleep(600)\n")
    started = start_command(svc, folder)
    svc.stop(started.id)
    time.sleep(0.5)
    assert state_of(svc) == "stopped" and windows.opened == []


def test_every_preview_ends_with_the_app(tmp_path: Path):
    svc = preview.PreviewService(bus=Bus(), windows=Windows())
    folder = command_project(tmp_path)
    start_command(svc, folder)
    start_static(svc, static_project(tmp_path), project="p2")
    until(lambda: state_of(svc) == "running" and state_of(svc, "p2") == "running", 20)
    process = svc._previews[svc.of_project("p1").id].process  # type: ignore[union-attr]
    svc.close()
    assert process.poll() is not None and {state_of(svc), state_of(svc, "p2")} == {"stopped"}


def test_the_command_runs_with_the_projects_own_tools_first_on_the_path(service, tmp_path: Path):
    svc, _, _ = service
    folder = command_project(tmp_path, "import os\nopen('path.txt', 'w').write(os.environ['PATH'])\n" + SERVER)
    (folder / ".venv" / "bin").mkdir(parents=True)  # a Python project (it has server.py): its own tools are here
    start_command(svc, folder)
    until(lambda: (folder / "path.txt").exists(), 20)
    path = (folder / "path.txt").read_text().split(os.pathsep)
    # A login shell may put its own folders in front (~/.local/bin); the project's tools still come before the system's.
    assert str(folder / ".venv" / "bin") in path and path.index(str(folder / ".venv" / "bin")) < path.index("/usr/bin")


def test_the_projects_tools_come_first_even_where_the_login_shell_resets_path(tmp_path: Path):
    """Debian's /etc/profile and many ~/.bash_profile files set PATH again: what the environment said is lost."""
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bash_profile").write_text("PATH=/usr/bin:/bin\n")
    tools = tmp_path / "tools"
    tools.mkdir()
    process = serving.start("echo \"$PATH\"", tmp_path, {**os.environ, "HOME": str(home), "PATH": f"{tools}:/usr/bin:/bin"}, tool_bin=tools)
    out = process.communicate(timeout=20)[0].decode().strip()
    assert out.split(os.pathsep)[0] == str(tools), out
    plain = serving.start("echo \"$PATH\"", tmp_path, {**os.environ, "HOME": str(home), "PATH": f"{tools}:/usr/bin:/bin"})
    assert str(tools) not in plain.communicate(timeout=20)[0].decode()  # what the environment alone would have given


def test_a_preview_in_the_sandbox_says_which_secret_files_it_runs_with_the_sample_of(service, tmp_path: Path):
    svc, _, _ = service
    project = command_project(tmp_path)
    (project / ".env").write_text("TOKEN=real")
    (project / ".env.example").write_text("TOKEN=\n")
    (project / "deploy.key").write_text("KEY")
    confinement = sandbox.confine(sandbox.Probe("/usr/bin/bwrap"), Policy(home=tmp_path, base=project), project.resolve())
    started = start_command(svc, project.resolve(), confinement=confinement)
    assert [(s.file, s.sample) for s in started.samples] == [(".env", ".env.example"), ("deploy.key", "")]
    until(lambda: state_of(svc) in ("failed", "running"), 20)
    assert svc.of_project("p1").samples == started.samples  # type: ignore[union-attr]
    svc.stop(started.id)
    plain = start_command(svc, project.resolve(), project="p2")  # no sandbox: the file is read itself
    assert plain.samples == ()


# -- in the sandbox -------------------------------------------------------------------------------


@pytest.fixture
def outside_tmp() -> Iterator[Path]:
    """A home folder outside /tmp: the sandbox's /tmp is private, so a folder under pytest's /tmp would vanish
    inside the command and the checks would pass for the wrong reason."""
    base = Path("/var/tmp")
    if not base.is_dir():
        pytest.skip("no /var/tmp to keep a test home outside /tmp")
    root = Path(tempfile.mkdtemp(prefix="meitapo-preview-", dir=base)).resolve()
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


@needs_bubblewrap
def test_a_preview_command_runs_in_the_sandbox_with_only_the_project_writable(service, outside_tmp: Path, monkeypatch: pytest.MonkeyPatch):
    svc, _, _ = service
    home = outside_tmp / "home"
    project = home / "project"
    project.mkdir(parents=True)
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY")
    script = (
        "import json, os, pathlib\n"
        "home = pathlib.Path(os.environ['TEST_HOME'])\n"
        "def attempt(path, write):\n"
        "    try:\n"
        "        path.write_text('x') if write else path.read_text()\n"
        "        return 'allowed'\n"
        "    except OSError:\n"
        "        return 'refused'\n"
        "report = {'home': attempt(home / 'planted.txt', True), 'project': attempt(pathlib.Path('written.txt'), True),\n"
        "          'ssh': attempt(home / '.ssh' / 'id_ed25519', False)}\n"
        "open('report.json', 'w').write(json.dumps(report))\n" + SERVER
    )
    (project / "server.py").write_text(script)
    monkeypatch.setenv("TEST_HOME", str(home.resolve()))
    policy = Policy(home=home.resolve(), private=(home / ".local" / "share" / "meitapo",), base=project.resolve())
    confinement = sandbox.confine(REAL_PROBE(), policy, project.resolve())
    assert confinement is not None
    view = start_command(svc, project.resolve(), confinement=confinement)
    assert view.sandbox == "on"
    until(lambda: (project / "report.json").exists() and state_of(svc) == "running", 30)
    assert json.loads((project / "report.json").read_text()) == {"home": "refused", "project": "allowed", "ssh": "refused"}
    assert not (home / "planted.txt").exists() and (project / "written.txt").exists()
    assert httpx.get(svc.of_project("p1").url, trust_env=False).text == "served by the project"  # type: ignore[union-attr]
