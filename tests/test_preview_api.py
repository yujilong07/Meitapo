"""The preview over the API (app/server.py, decision 101) and its native windows (app/desktop.py): what the sheet
is offered, what the press of "start" does, who may ask, and what happens to the windows. The windows are
fakes that record what they are asked; the servers are real, on 127.0.0.1."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from meitapo.agent import sandbox, serving, toolchains
from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app import desktop, preview
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.hardware.types import Note
from scripted import Model, call, sse, words

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
HEADERS = {TOKEN_HEADER: "secret"}

# A small web server on the port it is given, with a page a trial run can open.
SERVER = (
    "import http.server, os\n"
    "class Handler(http.server.BaseHTTPRequestHandler):\n"
    "    def do_GET(self):\n"
    "        body = b'<!doctype html><title>shop</title><h1>ok</h1>'\n"
    "        self.send_response(200); self.send_header('Content-Type', 'text/html')\n"
    "        self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)\n"
    "    def log_message(self, *args): pass\n"
    "http.server.ThreadingHTTPServer(('127.0.0.1', int(os.environ['PORT'])), Handler).serve_forever()\n"
)


class Windows:
    def __init__(self) -> None:
        self.opened: list[tuple[str, str, str]] = []
        self.closed: list[str] = []

    def open(self, key: str, title: str, url: str, on_closed: Callable[[], None]) -> None:
        self.opened.append((key, title, url))

    def close(self, key: str) -> None:
        self.closed.append(key)


def until(check: Callable[[], bool], seconds: float = 15.0) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if check():
            return
        time.sleep(0.05)
    raise AssertionError("did not happen in time")


@pytest.fixture
def api(tmp_path: Path) -> Iterator[tuple[AppContext, str, Path, Windows]]:
    """The API over a home with a project `shop` that holds a page, and a preview service with fake windows."""
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    shop = home / "shop"
    shop.mkdir()
    (shop / "index.html").write_text("<h1>shop</h1>")
    (shop / ".env").write_text("TOKEN=1")
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    bus = EventBus()  # one for the chats, the previews and the server, as the app wires them
    chats = ChatService(
        bus, lambda: "http://model", root=tmp_path / "chats", policy=lambda: policy,
        changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
    )  # fmt: skip
    project = chats.new_project(str(shop), "Shop")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><html><head><title>Meitapo</title></head></html>")
    windows = Windows()
    previews = preview.PreviewService(bus=bus, windows=windows, wait=8.0)
    ctx = AppContext(
        bus=bus, runtime=ModelRuntime(EventBus()), chats=chats, token="secret", port=PORT, static_dir=static,
        settings_path=tmp_path / "settings.json", previews=previews,
    )  # fmt: skip
    yield ctx, project.id, shop, windows
    previews.close()


def client_of(ctx: AppContext) -> TestClient:
    return TestClient(create_app(ctx), base_url=ORIGIN)


def current(client: TestClient, project: str) -> dict[str, Any] | None:
    return client.get(f"/api/projects/{project}/preview", headers=HEADERS).json()["preview"]


# -- what the sheet is offered -------------------------------------------------------------------------


def test_the_sheet_is_offered_what_the_project_declares_and_how_a_command_would_run(api):
    ctx, pid, shop, _ = api
    ctx.chats._sandbox_found = sandbox.Probe(None, Note(code="sandbox.missing", message="no sandbox in this test"))
    with client_of(ctx) as client:
        offer = client.get(f"/api/projects/{pid}/preview", headers=HEADERS)
        assert offer.status_code == 200
        assert offer.json() == {
            "folder": "~/shop", "suggestion": {"kind": "static", "command": "", "entry": "index.html", "source": "", "risks": []},
            "has_page": True, "sandbox": "off", "sandbox_code": "sandbox.missing", "samples": [], "preview": None,
        }  # fmt: skip
        (shop / "Procfile").write_text("web: python3 app.py\n")
        offer = client.get(f"/api/projects/{pid}/preview", headers=HEADERS).json()
        assert offer["suggestion"] == {
            "kind": "command", "command": "python3 app.py", "entry": "", "source": "Procfile", "risks": [],
        }
        assert offer["has_page"] is True  # the page is still there to choose


def test_a_missing_project_and_a_run_without_previews_are_not_found(api):
    ctx, pid, *_ = api
    with client_of(ctx) as client:
        assert client.get("/api/projects/nope/preview", headers=HEADERS).status_code == 404
        assert client.post("/api/projects/nope/preview", headers=HEADERS, json={"kind": "static"}).status_code == 404
    ctx.previews = None
    with client_of(ctx) as client:
        for refused in (client.get(f"/api/projects/{pid}/preview", headers=HEADERS), client.get("/api/previews", headers=HEADERS)):
            assert refused.status_code == 404 and refused.json()["code"] == "preview.unavailable"
        assert client.get("/api/state", headers=HEADERS).json()["previews"] == []


# -- the press of "start" ------------------------------------------------------------------------------


def test_starting_a_static_preview_serves_the_page_in_a_window_and_can_be_stopped(api):
    ctx, pid, shop, windows = api
    with client_of(ctx) as client:
        started = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json={"kind": "static"})
        assert started.status_code == 200
        view = started.json()
        assert (view["state"], view["kind"], view["folder"], view["sandbox"]) == ("starting", "static", "~/shop", "none")
        until(lambda: (current(client, pid) or {}).get("state") == "running")
        shown = current(client, pid)
        assert shown is not None and shown["url"].startswith("http://127.0.0.1:") and shown["url"] != f"{ORIGIN}/"
        assert windows.opened == [(view["id"], "Shop", shown["url"])]
        assert httpx.get(shown["url"], trust_env=False).text == "<h1>shop</h1>"
        assert httpx.get(shown["url"] + ".env", trust_env=False).status_code == 404  # the project's secret stays home
        assert "GET / 200" in client.get(f"/api/previews/{view['id']}/log", headers=HEADERS).json()["log"]
        state = client.get("/api/state", headers=HEADERS).json()
        assert [p["id"] for p in state["previews"]] == [view["id"]]
        assert client.get("/api/previews", headers=HEADERS).json()["previews"][0]["state"] == "running"

        assert client.post(f"/api/previews/{view['id']}/open", headers=HEADERS).status_code == 200
        assert len(windows.opened) == 2  # shown again
        refused = client.delete(f"/api/previews/{view['id']}", headers=HEADERS)
        assert (refused.status_code, refused.json()["code"]) == (409, "preview.running")

        stopped = client.post(f"/api/previews/{view['id']}/stop", headers=HEADERS)
        assert stopped.status_code == 200 and stopped.json()["state"] == "stopped" and windows.closed == [view["id"]]
        with pytest.raises(httpx.TransportError):
            httpx.get(shown["url"], trust_env=False, timeout=2)
        again = client.post(f"/api/previews/{view['id']}/open", headers=HEADERS)
        assert (again.status_code, again.json()["code"]) == (409, "preview.not_running")
        assert client.delete(f"/api/previews/{view['id']}", headers=HEADERS).json() == {"ok": True}
        assert client.get("/api/previews", headers=HEADERS).json() == {"previews": []}
        gone = client.post(f"/api/previews/{view['id']}/stop", headers=HEADERS)
        assert (gone.status_code, gone.json()["code"]) == (404, "preview.unknown")
        assert client.get(f"/api/previews/{view['id']}/log", headers=HEADERS).status_code == 404


def test_a_command_started_from_the_sheet_runs_in_the_projects_folder(api):
    ctx, pid, shop, _ = api
    (shop / "server.py").write_text(
        "import http.server, os\n"
        "class H(http.server.BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        self.send_response(200); self.send_header('Content-Length', '2'); self.end_headers(); self.wfile.write(b'ok')\n"
        "    def log_message(self, *a): pass\n"
        "http.server.ThreadingHTTPServer(('127.0.0.1', int(os.environ['PORT'])), H).serve_forever()\n"
    )
    with client_of(ctx) as client:
        body = {"kind": "command", "command": f"{shlex.quote(sys.executable)} server.py"}
        started = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json=body)
        assert started.status_code == 200 and started.json()["command"] == body["command"]
        until(lambda: (current(client, pid) or {}).get("state") == "running", 25)
        assert httpx.get((current(client, pid) or {})["url"], trust_env=False).text == "ok"


def test_a_command_gets_the_sandbox_the_models_commands_get(api, monkeypatch: pytest.MonkeyPatch):
    ctx, pid, shop, _ = api
    ctx.chats._sandbox_found = sandbox.Probe("/usr/bin/bwrap", None)  # as if bubblewrap works here
    asked: list[Any] = []

    def refuse(command: str, cwd: Path, env: dict[str, str], confinement: Any = None, **kwargs: Any) -> None:
        asked.append((command, cwd, confinement, kwargs))
        raise OSError("not run in this test")

    monkeypatch.setattr(serving, "start", refuse)
    with client_of(ctx) as client:
        offer = client.get(f"/api/projects/{pid}/preview", headers=HEADERS).json()
        assert (offer["sandbox"], offer["sandbox_code"]) == ("on", "")
        started = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json={"kind": "command", "command": "npm run dev"})
        assert started.json()["sandbox"] == "on"
        until(lambda: (current(client, pid) or {}).get("state") == "failed")
    command, cwd, confinement, kwargs = asked[0]
    assert (command, cwd.resolve(), kwargs["bound"]) == ("npm run dev", shop.resolve(), True)
    assert shop.resolve() in confinement.writable and confinement.program == "/usr/bin/bwrap"
    assert ctx.previews.of_project(pid).reason == "spawn_failed"  # type: ignore[union-attr]


def test_the_sheet_is_told_which_secret_files_the_command_runs_with_the_sample_of(api, monkeypatch: pytest.MonkeyPatch):
    ctx, pid, shop, _ = api
    (shop / ".env.example").write_text("TOKEN=\n")
    ctx.chats._sandbox_found = sandbox.Probe("/usr/bin/bwrap", None)

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise OSError("not run in this test")

    monkeypatch.setattr(serving, "start", refuse)
    with client_of(ctx) as client:
        offer = client.get(f"/api/projects/{pid}/preview", headers=HEADERS).json()
        assert offer["samples"] == [{"file": ".env", "sample": ".env.example"}]
        started = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json={"kind": "command", "command": "npm run dev"})
        assert started.json()["samples"] == [{"file": ".env", "sample": ".env.example"}]


@pytest.mark.parametrize(
    ("body", "status", "code"),
    [
        ({"kind": "command", "command": ""}, 422, "preview.bad_command"),
        ({"kind": "command", "command": "a\nb"}, 422, "preview.bad_command"),
        ({"kind": "command", "command": "x" * 1001}, 422, "preview.bad_command"),
    ],
)
def test_what_cannot_be_started_is_refused_with_its_code_and_the_right_status(api, body: dict, status: int, code: str):
    ctx, pid, *_ = api
    with client_of(ctx) as client:
        refused = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json=body)
    assert (refused.status_code, refused.json()["code"]) == (status, code) and ctx.previews.views() == []  # type: ignore[union-attr]


def test_a_kind_the_sheet_does_not_offer_and_a_folder_without_a_page_are_refused(api):
    ctx, pid, shop, _ = api
    with client_of(ctx) as client:
        assert client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json={"kind": "shell"}).status_code == 422
        (shop / "index.html").unlink()
        refused = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json={"kind": "static"})
        assert (refused.status_code, refused.json()["code"]) == (422, "preview.no_page")
        assert client.get(f"/api/projects/{pid}/preview", headers=HEADERS).json()["has_page"] is False


def test_only_so_many_previews_run_and_the_refusal_says_how_many(api, tmp_path: Path):
    ctx, pid, shop, _ = api
    with client_of(ctx) as client:
        for number in range(preview.MAX_PREVIEWS):
            other = tmp_path / "home" / f"site{number}"
            other.mkdir()
            (other / "index.html").write_text("x")
            made = ctx.chats.new_project(str(other), f"Site {number}")
            assert client.post(f"/api/projects/{made.id}/preview", headers=HEADERS, json={"kind": "static"}).status_code == 200
        refused = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json={"kind": "static"})
    assert (refused.status_code, refused.json()["code"], refused.json()["params"]) == (409, "preview.too_many", {"limit": "4"})


def test_removing_a_project_ends_its_preview(api):
    ctx, pid, _, windows = api
    with client_of(ctx) as client:
        view = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json={"kind": "static"}).json()
        until(lambda: (current(client, pid) or {}).get("state") == "running")
        assert client.delete(f"/api/projects/{pid}", headers=HEADERS).status_code == 200
        shown = client.get("/api/previews", headers=HEADERS).json()["previews"]
    assert [(p["id"], p["state"]) for p in shown] == [(view["id"], "stopped")] and windows.closed == [view["id"]]


# -- who may ask ----------------------------------------------------------------------------------------


def test_the_page_of_a_preview_cannot_drive_the_app(api):
    """The preview is the project's code on a port of its own: it has no token, and its origin is not the app's."""
    ctx, pid, *_ = api
    with client_of(ctx) as client:
        started = client.post(f"/api/projects/{pid}/preview", headers=HEADERS, json={"kind": "static"}).json()
        until(lambda: (current(client, pid) or {}).get("state") == "running")
        theirs = (current(client, pid) or {})["url"].rstrip("/")
        routes = [
            ("GET", f"/api/projects/{pid}/preview"), ("POST", f"/api/projects/{pid}/preview"), ("GET", "/api/previews"),
            ("GET", f"/api/previews/{started['id']}/log"), ("POST", f"/api/previews/{started['id']}/stop"),
            ("POST", f"/api/previews/{started['id']}/open"), ("DELETE", f"/api/previews/{started['id']}"), ("GET", "/api/state"),
        ]  # fmt: skip
        for method, route in routes:
            body: dict[str, Any] = {"json": {"kind": "command", "command": "id"}} if method == "POST" and route.endswith("/preview") else {}
            # What the page can send: its own origin, and no token (it cannot read the app's).
            from_page = client.request(method, route, headers={"Origin": theirs}, **body)
            assert from_page.status_code == 403, (method, route)
            # Nor with a token it guessed or had shown to it, from its own origin.
            assert client.request(method, route, headers={**HEADERS, "Origin": theirs}, **body).status_code == 403, (method, route)
            # And no token, no answer, from anywhere.
            assert client.request(method, route, **body).status_code == 403, (method, route)
        assert current(client, pid)["state"] == "running"  # type: ignore[index]
        assert [p["command"] for p in ctx.previews.views()] == [""]  # nothing was started by those requests


# -- the native windows ---------------------------------------------------------------------------------


class FakeEvent:
    def __init__(self) -> None:
        self.handlers: list[Callable[[], None]] = []

    def __iadd__(self, handler: Callable[[], None]) -> FakeEvent:
        self.handlers.append(handler)
        return self

    def fire(self) -> None:
        for handler in list(self.handlers):
            handler()


class FakeWindow:
    def __init__(self, title: str, url: str, **options: Any) -> None:
        self.title, self.url, self.options = title, url, options
        self.events = SimpleNamespace(closed=FakeEvent())
        self.destroyed = self.shown = self.restored = 0

    def destroy(self) -> None:
        self.destroyed += 1
        self.events.closed.fire()  # pywebview says "closed" for a window the program destroyed too

    def show(self) -> None:
        self.shown += 1

    def restore(self) -> None:
        self.restored += 1


@pytest.fixture
def webview(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    fake = ModuleType("webview")
    fake.windows = []  # type: ignore[attr-defined]
    fake.refuse = False  # type: ignore[attr-defined]

    def create_window(title: str, url: str, **options: Any) -> FakeWindow | None:
        if fake.refuse:  # type: ignore[attr-defined]
            return None
        window = FakeWindow(title, url, **options)
        fake.windows.append(window)  # type: ignore[attr-defined]
        return window

    fake.create_window = create_window  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "webview", fake)
    return fake


def test_a_preview_window_shows_the_address_apart_from_the_app_and_has_no_bridge_to_the_core(webview: Any):
    windows = desktop.PreviewWindows()
    windows.open("a", "Shop", "http://127.0.0.1:5555/", lambda: None)
    (made,) = webview.windows
    assert (made.title, made.url) == ("Shop", "http://127.0.0.1:5555/")
    assert "js_api" not in made.options and made.options["text_select"] is True  # nothing of the core reaches the page


def test_the_same_preview_is_one_window_that_is_brought_to_the_front(webview: Any):
    windows = desktop.PreviewWindows()
    windows.open("a", "Shop", "http://127.0.0.1:5555/", lambda: None)
    windows.open("a", "Shop", "http://127.0.0.1:5555/", lambda: None)
    (made,) = webview.windows
    assert (made.restored, made.shown) == (1, 1)


def test_the_user_closing_a_window_tells_the_preview_and_meitapo_closing_it_does_not(webview: Any):
    windows = desktop.PreviewWindows()
    told: list[str] = []
    windows.open("a", "A", "http://127.0.0.1:1/", lambda: told.append("a"))
    windows.open("b", "B", "http://127.0.0.1:2/", lambda: told.append("b"))
    first, second = webview.windows
    first.events.closed.fire()  # the user closed A
    until(lambda: told == ["a"])
    windows.close("b")  # Meitapo closed B (its preview was stopped)
    time.sleep(0.2)
    assert second.destroyed == 1 and told == ["a"]  # B's preview already knows
    windows.close("b")  # twice is harmless
    first.events.closed.fire()  # a late second "closed" tells nobody again
    time.sleep(0.2)
    assert told == ["a"]


def test_the_service_hears_a_closed_window_on_a_thread_of_its_own(webview: Any):
    """The window's thread may be waiting for the service while the service holds its lock opening another window."""
    windows = desktop.PreviewWindows()
    seen: list[str] = []
    windows.open("a", "A", "http://127.0.0.1:1/", lambda: seen.append(threading.current_thread().name))
    webview.windows[0].events.closed.fire()
    until(lambda: bool(seen))
    assert seen == ["meitapo-preview-closed"]


def test_every_preview_window_is_closed_when_the_apps_window_is(webview: Any):
    windows = desktop.PreviewWindows()
    told: list[str] = []
    windows.open("a", "A", "http://127.0.0.1:1/", lambda: told.append("a"))
    windows.open("b", "B", "http://127.0.0.1:2/", lambda: told.append("b"))
    windows.close_all()
    time.sleep(0.2)
    assert [w.destroyed for w in webview.windows] == [1, 1] and told == []  # the app ends: nobody is asked


def test_a_window_that_cannot_be_made_is_an_error_the_service_survives(webview: Any, tmp_path: Path):
    webview.refuse = True
    windows = desktop.PreviewWindows()
    with pytest.raises(RuntimeError):
        windows.open("a", "A", "http://127.0.0.1:1/", lambda: None)
    svc = preview.PreviewService(bus=EventBus(), windows=windows)
    try:
        (tmp_path / "site").mkdir()
        (tmp_path / "site" / "index.html").write_text("x")
        svc.start(project_id="p", title="Site", folder=tmp_path / "site", shown="~/site", kind="static")
        until(lambda: svc.of_project("p") is not None and svc.of_project("p").state == "running")  # type: ignore[union-attr]
        assert svc.of_project("p").window is False  # type: ignore[union-attr]
    finally:
        svc.close()


# -- the command the user does not have to type (decision 103) ---------------------------------------


def model_answers(ctx: AppContext, content: str, asked: list[dict], status: int = 200) -> None:
    def model(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        return httpx.Response(status, json={"choices": [{"message": {"content": content}}]})

    ctx.chats._client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(model))


def test_when_no_file_declares_a_command_the_model_reads_the_project(api):
    ctx, project, shop, _ = api
    (shop / "index.html").unlink()
    (shop / "app.py").write_text("app = Flask(__name__)\n")
    asked: list[dict] = []
    model_answers(ctx, json.dumps({"command": "flask run --host 0.0.0.0 --port 5000"}), asked)
    with client_of(ctx) as client:
        assert client.get(f"/api/projects/{project}/preview", headers=HEADERS).json()["suggestion"]["kind"] == "none"
        found = client.post(f"/api/projects/{project}/preview/guess", headers=HEADERS).json()
        assert found == {"command": "flask run --host 127.0.0.1 --port {port}", "risks": []}
        assert client.get("/api/previews", headers=HEADERS).json() == {"previews": []}  # offered, never run
    told = asked[0]["messages"][-1]["content"]
    assert "Flask(__name__)" in told and "TOKEN=1" not in told


def test_a_command_from_the_model_that_would_delete_files_says_so(api):
    ctx, project, _, _ = api
    model_answers(ctx, json.dumps({"command": "rm -rf build && python3 app.py"}), [])
    with client_of(ctx) as client:
        assert client.post(f"/api/projects/{project}/preview/guess", headers=HEADERS).json()["risks"] == ["deletes"]


def test_a_model_that_cannot_answer_is_said_so_with_a_code(api):
    ctx, project, _, _ = api
    model_answers(ctx, "", [], status=500)
    with client_of(ctx) as client:
        response = client.post(f"/api/projects/{project}/preview/guess", headers=HEADERS)
        assert (response.status_code, response.json()["code"]) == (409, "preview.guess_failed")
        ctx.chats._base_url = lambda: None
        response = client.post(f"/api/projects/{project}/preview/guess", headers=HEADERS)
        assert (response.status_code, response.json()["code"]) == (409, "model.not_ready")
        assert client.post("/api/projects/nope/preview/guess", headers=HEADERS).status_code == 404
        assert client.post(f"/api/projects/{project}/preview/guess").status_code == 403  # no token


def test_the_sheets_own_question_is_answered_once_for_the_same_files(api):
    ctx, project, shop, _ = api
    asked: list[dict] = []
    model_answers(ctx, json.dumps({"command": "python3 app.py"}), asked)
    url = f"/api/projects/{project}/preview/guess"
    with client_of(ctx) as client:
        for _ in range(2):
            assert client.post(url, headers=HEADERS, json={}).json()["command"] == "python3 app.py"
        assert len(asked) == 1
        assert client.post(url, headers=HEADERS, json={"asked": True}).status_code == 200 and len(asked) == 2  # pressed
        (shop / "app.py").write_text("print('new')\n")
        assert client.post(url, headers=HEADERS, json={}).status_code == 200 and len(asked) == 3  # other files


def test_while_a_task_runs_the_model_is_asked_only_when_the_user_presses(api):
    """One slot: a question of the app's own would cost the running task its prompt cache."""
    ctx, project, _, _ = api
    asked: list[dict] = []
    model_answers(ctx, json.dumps({"command": "python3 app.py"}), asked)
    ctx.chats._running = ctx.chats.tasks.add("a chat", "build it", False)
    url = f"/api/projects/{project}/preview/guess"
    with client_of(ctx) as client:
        response = client.post(url, headers=HEADERS, json={})
        assert (response.status_code, response.json()["code"], asked) == (409, "preview.guess_busy", [])
        assert client.post(url, headers=HEADERS, json={"asked": True}).json()["command"] == "python3 app.py"
        assert client.post(url, headers=HEADERS, json={}).json()["command"] == "python3 app.py"  # known by now
        assert len(asked) == 1


def test_a_command_that_served_is_offered_again_and_one_that_stops_working_is_forgotten(api):
    ctx, project, shop, _ = api
    (shop / "serve.py").write_text(SERVER)
    python = shlex.quote(sys.executable)
    with client_of(ctx) as client:

        def offered() -> dict:
            return client.get(f"/api/projects/{project}/preview", headers=HEADERS).json()["suggestion"]

        def start(command: str) -> None:
            body = {"kind": "command", "command": command}
            assert client.post(f"/api/projects/{project}/preview", headers=HEADERS, json=body).status_code == 200

        start(f"{python} serve.py")
        until(lambda: offered()["source"] == "worked")
        assert offered() == {
            "kind": "command", "command": f"{python} serve.py", "entry": "", "source": "worked", "risks": [],
        }
        start("false")  # another command that fails changes nothing
        until(lambda: current(client, project)["state"] == "failed")
        assert offered()["command"] == f"{python} serve.py"
        (shop / "serve.py").unlink()
        start(f"{python} serve.py")
        until(lambda: offered()["source"] != "worked")
        assert offered()["kind"] == "static"  # the page the folder has


def test_an_old_failed_preview_in_the_list_does_not_erase_a_newer_command(api):
    ctx, project, _, _ = api
    failed = {"id": "a", "project_id": project, "kind": "command", "command": "make run", "state": "failed"}
    ran = {"id": "b", "project_id": project, "kind": "command", "command": "make run", "state": "running"}
    ctx.chats._on_previews({"previews": [ran, failed]})  # newest first, as the list is kept
    assert ctx.chats.projects.get(project).start == "make run"
    ctx.chats._on_previews({"previews": [ran, failed]})  # the same states again, with another preview's event
    ctx.chats.projects.set_start(project, "npm start")
    ctx.chats._on_previews({"previews": [ran, failed]})
    assert ctx.chats.projects.get(project).start == "npm start"


def test_the_command_a_trial_run_passed_with_is_offered_by_the_preview(api):
    """The build's own check started the server and used it: the preview does not ask again."""
    ctx, project, shop, _ = api
    start = f"{shlex.quote(sys.executable)} server.py"
    plan = {"folder": "~/shop", "files": [{"path": "server.py", "purpose": "a web server"}], "start": start, "kind": "server"}
    replies = [json.dumps(plan), f"```python\n{SERVER}```"]

    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "done_when" in json.dumps(body.get("response_format", {})):
            content = json.dumps({"changes": True, "done_when": ["~/shop/server.py serves a page"]})
        else:
            content = replies.pop(0) if replies else "done"
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    ctx.chats._client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(model))

    async def build() -> None:
        chat = ctx.chats.create(project)
        ctx.chats.send(chat.id, "створи простий веб-сервер у ~/shop")
        running = ctx.chats._tasks[chat.id]
        while not running.done():
            for waiting in list(ctx.chats._approvals):
                ctx.chats.decide(chat.id, waiting, "approve")
            await asyncio.sleep(0.01)

    asyncio.run(asyncio.wait_for(build(), 40))
    assert ctx.chats.projects.get(project).start == start
    assert preview.suggest(shop, ctx.chats.preview_target(project).worked).source == "worked"


def test_where_a_trials_command_is_remembered(api):
    ctx, project, shop, _ = api
    chats = ctx.chats
    chat = chats.create(project)
    (shop / "web").mkdir()
    chats._remember_start(chat, shop / "web", None, "python3 app.py")
    assert chats.projects.get(project).start == "cd web && python3 app.py"
    for root, chain in ((shop.parent, None), (shop, next(c for c in toolchains.toolchains() if c.id == "web"))):
        chats._remember_start(chat, root, chain, "python3 -m http.server")
        assert chats.projects.get(project).start == "cd web && python3 app.py"  # outside it; a folder of pages
    chats._remember_start(chats.create(), shop, None, "python3 other.py")  # a chat of no project
    assert chats.projects.get(project).start == "cd web && python3 app.py"
    node = next(c for c in toolchains.toolchains() if c.id == "node")  # pages with a script look like node's
    chats._remember_start(chat, shop, node, "python3 -m http.server {port} --bind 127.0.0.1")
    assert chats.projects.get(project).start == "cd web && python3 app.py"  # it would hand out .env and .git
    chats._remember_start(chat, shop, None, "uvicorn a:app --host 0.0.0.0 --port 8000")
    assert chats.projects.get(project).start == "uvicorn a:app --host 127.0.0.1 --port {port}"


# -- "let the model fix it" (decision 105) ----------------------------------------------------------

# A server whose start page is broken until STATUS says otherwise.
BROKEN = SERVER.replace(
    "    def do_GET(self):\n",
    "    def do_GET(self):\n        if STATUS != 200:\n            self.send_response(STATUS); self.send_header('Content-Length', '15')\n"
    "            self.end_headers(); self.wfile.write(b'missing request'); return\n",
).replace("import http.server, os\n", "import http.server, os\nSTATUS = 422\n")


def run_broken(client: TestClient, project: str, shop: Path, script: str = BROKEN) -> dict[str, Any]:
    (shop / "serve.py").write_text(script)
    body = {"kind": "command", "command": f"{shlex.quote(sys.executable)} serve.py"}
    view = client.post(f"/api/projects/{project}/preview", headers=HEADERS, json=body).json()
    until(lambda: (current(client, project) or {}).get("state") == "running", 25)
    return view


def noticed(client: TestClient, view: dict[str, Any]) -> None:
    """Until the app has asked the running server for its start page: that follows "running" by a moment."""
    until(lambda: bool(client.get(f"/api/previews/{view['id']}/log", headers=HEADERS).json()["faults"]))


def scripted_model(ctx: AppContext, steps: list[bytes], guided: list[str]) -> Model:
    model = Model(steps, guided)
    ctx.chats._client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(model))
    ctx.chats._auto_decide = lambda call: "approve"
    return model


def done(ctx: AppContext, chat_id: str) -> None:
    until(lambda: not ctx.chats.is_busy(chat_id), 40)


def test_an_error_of_the_previewed_server_is_noticed_and_can_be_reported(api):
    ctx, project, shop, _ = api
    with client_of(ctx) as client:
        view = run_broken(client, project, shop)

        def faults_now() -> list[dict]:
            return client.get(f"/api/previews/{view['id']}/log", headers=HEADERS).json()["faults"]

        until(lambda: bool(faults_now()) and bool(faults_now()[0]["answer"]))  # the start page, asked by the app
        assert faults_now() == [{"method": "GET", "path": "/", "status": 422, "answer": "missing request"}]
        report = client.get(f"/api/previews/{view['id']}/report", headers=HEADERS).json()
        assert report["faults"] == faults_now() and report["command"].endswith(" serve.py") and report["folder"] == "~/shop"
        assert str(shop.parent) not in report["log"]
        (shop / "serve.py").unlink()
        assert client.get("/api/previews/nope/report", headers=HEADERS).status_code == 404
        assert client.get(f"/api/previews/{view['id']}/report").status_code == 403


def test_the_report_reads_what_a_page_opened_later_answered(api):
    """The user clicks on in the preview: the log names the page, and the report asks for its answer."""
    ctx, project, shop, _ = api
    script = SERVER.replace(
        "    def do_GET(self):\n",
        "    def do_GET(self):\n        if self.path == '/save':\n            self.send_response(500); "
        "self.send_header('Content-Length', '14'); self.end_headers(); self.wfile.write(b'no such column'); return\n",
    ).replace("    def log_message(self, *args): pass\n", "")
    with client_of(ctx) as client:
        view = run_broken(client, project, shop, script)
        assert httpx.get(current(client, project)["url"] + "save", trust_env=False).status_code == 500  # type: ignore[index]
        report = client.get(f"/api/previews/{view['id']}/report", headers=HEADERS).json()
        assert report["faults"] == [{"method": "GET", "path": "/save", "status": 500, "answer": "no such column"}]


def test_the_press_starts_a_task_that_fixes_the_preview_and_checks_it_with_the_previews_command(api):
    ctx, project, shop, _ = api
    (shop / "requirements.txt").write_text("nothing-to-install\n")  # it has started: nothing is set up again
    remedy = {"cause": "the status", "action": "edit_file", "path": "serve.py", "old": "STATUS = 422", "new": "STATUS = 200",
              "content": "", "command": ""}  # fmt: skip
    with client_of(ctx) as client:
        view = run_broken(client, project, shop)
        model = scripted_model(ctx, [words("Виправив.")] * 3, [json.dumps(remedy)] + ["{}"] * 3)
        said = "Виправ помилку в проєкті ~/shop: GET / відповідає 422."
        made = client.post(f"/api/previews/{view['id']}/fix", headers=HEADERS, json={"text": said}).json()
        assert made["project"] == project
        done(ctx, made["id"])
        chat = ctx.chats.get(made["id"])
        task = ctx.chats.tasks.of_chat(chat.id)[0]
        assert chat.messages[0].content == said and (task.check, task.ran) == (view["command"], True)
        calls = [c for m in chat.messages for c in m.tool_calls if c.name in ("trial_run", "run_command")]
        assert [(c.name, c.status) for c in calls] == [("trial_run", "error"), ("trial_run", "done")]
        assert {json.loads(c.arguments)["command"] for c in calls} == {view["command"]}
        assert "STATUS = 200" in (shop / "serve.py").read_text()
        assert not any("shows the problem" in json.dumps(r["messages"]) for r in model.requests)  # not asked for one


def test_a_passing_check_that_did_not_make_a_reported_request_leaves_it_to_the_model(api):
    """The start page fails and so does a POST the trial never sends: the app fixes the one it can check."""
    ctx, project, shop, _ = api
    script = BROKEN.replace(
        "    def do_GET(self):\n",
        "    def do_POST(self):\n        self.send_response(500); self.send_header('Content-Length', '0'); self.end_headers()\n"
        "    def do_GET(self):\n",
    ).replace("    def log_message(self, *args): pass\n", "")
    remedy = {"cause": "the status", "action": "edit_file", "path": "serve.py", "old": "STATUS = 422", "new": "STATUS = 200",
              "content": "", "command": ""}  # fmt: skip
    with client_of(ctx) as client:
        view = run_broken(client, project, shop, script)
        noticed(client, view)
        assert httpx.post(current(client, project)["url"] + "order", trust_env=False).status_code == 500  # type: ignore[index]
        model = scripted_model(ctx, [words("Дивлюсь на /order.")] * 3, [json.dumps(remedy)] + ["{}"] * 3)
        made = client.post(f"/api/previews/{view['id']}/fix", headers=HEADERS, json={"text": "Виправ помилки"}).json()
        done(ctx, made["id"])
        chat = ctx.chats.get(made["id"])
        assert ctx.chats.tasks.of_chat(chat.id)[0].faults == ["GET /", "POST /order"]
        notes = [m.detail for m in chat.messages if m.role == "note" and m.kind == "unreached"]
        assert notes == [{"requests": "POST /order"}]
        assert model.stepped[0]["tool_choice"] == "auto"  # not just words about a check that passed
        assert "did not make these requests" in json.dumps(model.stepped[0]["messages"])
        # The model changed nothing: what the app had checked is not run again.
        assert [c.status for m in chat.messages for c in m.tool_calls if c.name == "trial_run"] == ["error", "done"]
        assert not [m for m in chat.messages if m.role == "note" and m.kind == "unchecked"]


def test_a_passing_check_after_the_users_answer_still_asks_for_the_reported_requests(api):
    """The reply to a fix's question went past the app's repair, which alone compared the check with the report."""
    ctx, project, shop, _ = api
    script = BROKEN.replace(
        "    def do_GET(self):\n",
        "    def do_POST(self):\n        self.send_response(500); self.send_header('Content-Length', '0'); self.end_headers()\n"
        "    def do_GET(self):\n",
    ).replace("    def log_message(self, *args): pass\n", "")
    looked = call("read_file", {"path": "~/shop/serve.py"})
    change = call("edit_file", json.dumps({"path": "serve.py", "old_text": "STATUS = 422", "new_text": "STATUS = 200"}))
    with client_of(ctx) as client:
        view = run_broken(client, project, shop, script)
        noticed(client, view)
        assert httpx.post(current(client, project)["url"] + "order", trust_env=False).status_code == 500  # type: ignore[index]
        steps = [sse(looked), sse(call("ask_user", {"question": "Виправити?", "options": ["Так", "Ні"]})),
                 sse(looked), sse(change)] + [words("Готово.")] * 4
        model = scripted_model(ctx, steps, ["{}"] * 4)
        made = client.post(f"/api/previews/{view['id']}/fix", headers=HEADERS, json={"text": "Виправ помилки"}).json()
        done(ctx, made["id"])
        assert client.post(f"/api/chats/{made['id']}/messages", headers=HEADERS, json={"text": "Так"}).status_code == 200
        done(ctx, made["id"])
        chat = ctx.chats.get(made["id"])
        notes = [m.detail for m in chat.messages if m.role == "note" and m.kind == "unreached"]
        assert notes == [{"requests": "POST /order"}]
        assert "did not make these requests" in json.dumps(model.stepped[-1]["messages"])


def test_what_the_model_changes_after_the_check_is_checked_with_the_previews_command(api):
    ctx, project, shop, _ = api
    change = json.dumps({"path": "serve.py", "old_text": "<h1>ok</h1>", "new_text": "<h1>saved</h1>"})
    with client_of(ctx) as client:
        view = run_broken(client, project, shop, SERVER)  # the check finds nothing: the model takes the report
        model = scripted_model(ctx, [sse(call("edit_file", change)), words("Змінив.")] + [words("Готово.")] * 3, ["{}"] * 3)
        made = client.post(f"/api/previews/{view['id']}/fix", headers=HEADERS, json={"text": "Виправ: /save дає 500"}).json()
        done(ctx, made["id"])
        chat = ctx.chats.get(made["id"])
        trials = [c for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
        assert [json.loads(c.arguments)["command"] for c in trials] == [view["command"]] * 2
        assert not any("start command" in json.dumps(r.get("response_format", {})) for r in model.requests)
        assert not [m for m in chat.messages if m.role == "note" and m.kind == "unchecked"]


def test_what_the_server_answered_is_tidied_before_the_report(api):
    ctx, project, shop, _ = api
    said = f"error in {Path.home()}/lib/site.py"
    script = BROKEN.replace("'15'", f"'{len(said.encode())}'").replace("b'missing request'", f"{said.encode()!r}")
    with client_of(ctx) as client:
        view = run_broken(client, project, shop, script)
        noticed(client, view)
        report = client.get(f"/api/previews/{view['id']}/report", headers=HEADERS).json()
        assert report["faults"][0]["answer"] == "error in .../site.py"


def test_the_answer_to_a_fixs_question_goes_on_with_the_same_fix(api):
    """The model asked whether to fix it one way; asked for a command anew, it named `uvicorn --reload` with no
    port, and the check ran that instead of the preview's command."""
    ctx, project, shop, _ = api
    ask = call("ask_user", {"question": "Виправити через Request?", "options": ["Так", "Ні"]})
    with client_of(ctx) as client:
        view = run_broken(client, project, shop, SERVER)  # the check finds nothing: the model takes the report
        looked = call("read_file", {"path": "~/shop/serve.py"})  # asked before looking, it would be sent back
        fix = call("write_file", {"path": "~/shop/serve.py", "content": SERVER + "\n# through Request\n"})
        model = scripted_model(ctx, [sse(looked), sse(ask), sse(looked), sse(fix)] + [words("Готово.")] * 4, ["{}"] * 4)
        made = client.post(f"/api/previews/{view['id']}/fix", headers=HEADERS, json={"text": "Виправ: /save дає 500"}).json()
        done(ctx, made["id"])
        assert ctx.chats.tasks.of_chat(made["id"])[-1].outcome == "asked"
        reply = f"/api/chats/{made['id']}/messages"
        assert client.post(reply, headers=HEADERS, json={"text": "Так, виправте через Request"}).status_code == 200
        done(ctx, made["id"])
        first, second = ctx.chats.tasks.of_chat(made["id"])
        assert (second.check, second.ran, second.faults) == (first.check, first.ran, first.faults)
        chat = ctx.chats.get(made["id"])
        trials = [json.loads(c.arguments)["command"] for m in chat.messages for c in m.tool_calls if c.name == "trial_run"]
        assert trials == [view["command"]] * 2  # the change is checked the preview's way
        assert not any("shows the problem" in json.dumps(r["messages"]) for r in model.requests)
        # A request after a task that did not ask is its own: nothing is carried into it.
        assert client.post(reply, headers=HEADERS, json={"text": "Дякую"}).status_code == 200
        done(ctx, made["id"])
        assert ctx.chats.tasks.of_chat(made["id"])[-1].check == ""


def test_no_to_a_fixs_question_changes_nothing(api):
    """The reply was taken for "go on": the app ran the check again, diagnosed it and wrote a fix the user had
    just refused."""
    ctx, project, shop, _ = api
    ask = call("ask_user", {"question": "Виправити через Request?", "options": ["Так", "Ні"]})
    wanted = json.dumps({"cause": "x", "action": "edit_file", "path": "serve.py", "old": "http.server", "new": "HTTP.server"})
    gave_up = json.dumps({"cause": "x", "action": "give_up"})  # its judgement; an answer with no cause is asked again
    with client_of(ctx) as client:
        view = run_broken(client, project, shop)
        script = (shop / "serve.py").read_text()
        looked = call("read_file", {"path": "~/shop/serve.py"})
        scripted_model(ctx, [sse(looked), sse(ask)] + [words("Гаразд, не змінюю.")] * 4, [gave_up, wanted, wanted, "{}"])
        made = client.post(f"/api/previews/{view['id']}/fix", headers=HEADERS, json={"text": "Виправ: / дає 422"}).json()
        done(ctx, made["id"])
        assert ctx.chats.tasks.of_chat(made["id"])[-1].outcome == "asked"
        assert client.post(f"/api/chats/{made['id']}/messages", headers=HEADERS, json={"text": "Ні"}).status_code == 200
        done(ctx, made["id"])
        chat = ctx.chats.get(made["id"])
        calls = [c.name for m in chat.messages for c in m.tool_calls]
        assert calls.count("trial_run") == 1 and "edit_file" not in calls and "write_file" not in calls
        assert (shop / "serve.py").read_text() == script
        assert not [m.detail for m in chat.messages if m.role == "note" and m.kind == "push"]  # nor pushed to


def test_when_the_check_finds_nothing_the_model_takes_the_report_itself(api):
    """The user saw an error on a page the trial does not reach."""
    ctx, project, shop, _ = api
    with client_of(ctx) as client:
        view = run_broken(client, project, shop, SERVER)
        model = scripted_model(ctx, [words("Дивлюсь на сторінку /save.")] * 3, ["{}"] * 3)
        made = client.post(f"/api/previews/{view['id']}/fix", headers=HEADERS, json={"text": "Виправ: /save дає 500"}).json()
        done(ctx, made["id"])
        assert model.stepped and "/save" in json.dumps(model.stepped[0]["messages"], ensure_ascii=False)
        assert model.stepped[0]["tool_choice"] == "auto"  # it works on the report, not just words about a passed check
        trials = [c for m in ctx.chats.get(made["id"]).messages for c in m.tool_calls if c.name == "trial_run"]
        assert [c.status for c in trials] == ["done"]


def test_a_fix_of_a_folder_of_pages_is_checked_by_serving_it(api):
    ctx, project, shop, _ = api
    (shop / "script.js").write_text("document.title = 'shop'\n")  # pages with a script look like node's
    with client_of(ctx) as client:
        view = client.post(f"/api/projects/{project}/preview", headers=HEADERS, json={"kind": "static"}).json()
        scripted_model(ctx, [words("Готово.")] * 3, ["{}"] * 3)
        made = client.post(f"/api/previews/{view['id']}/fix", headers=HEADERS, json={"text": "Подивись на перегляд"}).json()
        done(ctx, made["id"])
        assert ctx.chats.tasks.of_chat(made["id"])[0].check == "python3 -m http.server {port} --bind 127.0.0.1"
        trials = [c for m in ctx.chats.get(made["id"]).messages for c in m.tool_calls if c.name == "trial_run"]
        assert [c.status for c in trials] == ["done"]  # checked whatever the words say: the press is the request
        assert ctx.chats.projects.get(project).start == ""  # the pages stay served by the preview, not by http.server


def test_no_empty_chat_is_left_when_the_fix_cannot_start(api):
    ctx, project, _, _ = api
    with client_of(ctx) as client:
        view = client.post(f"/api/projects/{project}/preview", headers=HEADERS, json={"kind": "static"}).json()
        url, before = f"/api/previews/{view['id']}/fix", len(ctx.chats.list())
        response = client.post(url, headers=HEADERS, json={"text": "  "})
        assert (response.status_code, response.json()["code"]) == (409, "chat.empty")
        ctx.chats._base_url = lambda: None
        response = client.post(url, headers=HEADERS, json={"text": "Виправ"})
        assert (response.status_code, response.json()["code"]) == (409, "model.not_ready")
        assert len(ctx.chats.list()) == before
        assert client.post("/api/previews/nope/fix", headers=HEADERS, json={"text": "x"}).status_code == 404
