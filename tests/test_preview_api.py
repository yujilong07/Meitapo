"""The preview over the API (app/server.py, decision 101) and its native windows (app/desktop.py): what the sheet
is offered, what the press of "start" does, who may ask, and what happens to the windows. The windows are
fakes that record what they are asked; the servers are real, on 127.0.0.1."""

from __future__ import annotations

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

from meitapo.agent import sandbox, serving
from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app import desktop, preview
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.hardware.types import Note

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
HEADERS = {TOKEN_HEADER: "secret"}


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
    chats = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats", policy=lambda: policy,
        changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
    )  # fmt: skip
    project = chats.new_project(str(shop), "Shop")
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><html><head><title>Meitapo</title></head></html>")
    windows = Windows()
    previews = preview.PreviewService(bus=EventBus(), windows=windows, wait=8.0)
    ctx = AppContext(
        bus=EventBus(), runtime=ModelRuntime(EventBus()), chats=chats, token="secret", port=PORT, static_dir=static,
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
            "folder": "~/shop", "suggestion": {"kind": "static", "command": "", "entry": "index.html", "source": ""},
            "has_page": True, "sandbox": "off", "sandbox_code": "sandbox.missing", "preview": None,
        }  # fmt: skip
        (shop / "Procfile").write_text("web: python3 app.py\n")
        offer = client.get(f"/api/projects/{pid}/preview", headers=HEADERS).json()
        assert offer["suggestion"] == {"kind": "command", "command": "python3 app.py", "entry": "", "source": "Procfile"}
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
    assert (command, cwd.resolve(), kwargs) == ("npm run dev", shop.resolve(), {"bound": True})
    assert shop.resolve() in confinement.writable and confinement.program == "/usr/bin/bwrap"
    assert ctx.previews.of_project(pid).reason == "spawn_failed"  # type: ignore[union-attr]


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
