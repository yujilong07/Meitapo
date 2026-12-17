"""Drives the built interface in WebKitGTK, offscreen and private, against the real core.

The core runs in this process on 127.0.0.1, with a home folder of its own (a temporary folder
unless one is given). No model is needed: the runtime is marked ready and the checks add the
tasks they need to the task store directly. Nothing reaches the network.

Used by the check scripts next to this file. Not part of the test suite: pytest does not run
it, because it needs a display, GTK 3 and WebKit2 4.1 (see README.md).
"""

from __future__ import annotations

import json
import threading
import time
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, Gtk, WebKit2  # noqa: E402

import uvicorn  # noqa: E402

from meitapo.agent.changes import ChangeLog  # noqa: E402
from meitapo.agent.workspace import Policy  # noqa: E402
from meitapo.app.chat import ChatService  # noqa: E402
from meitapo.app.github import GithubService  # noqa: E402
from meitapo.app.jira import JiraService, account_of  # noqa: E402
from meitapo.app.preview import PreviewService  # noqa: E402
from meitapo.app.pulls import PullWatcher  # noqa: E402
from meitapo.settings import load_settings  # noqa: E402
from meitapo.app.desktop import STATIC_DIR  # noqa: E402
from meitapo.app.events import EventBus  # noqa: E402
from meitapo.app.explainer import Explainer  # noqa: E402
from meitapo.app.runtime import ModelRuntime, Phase  # noqa: E402
from meitapo.app.server import AppContext, create_app, new_token  # noqa: E402
from meitapo.review.service import Review, ReviewService  # noqa: E402
from meitapo.running import Watcher  # noqa: E402
from meitapo.engines.server import free_port  # noqa: E402

# WebView.run_javascript is deprecated in WebKit2 4.1 but is the call that exists there.
warnings.filterwarnings("ignore", message=".*is deprecated")

MAIN = GLib.MainContext.default()

# The page's own probe: content-policy violations and script errors are recorded, not only shown.
PROBE = """
window.__problems = [];
document.addEventListener('securitypolicyviolation', (e) => __problems.push('csp:' + e.violatedDirective + ':' + e.blockedURI));
window.addEventListener('error', (e) => __problems.push('error:' + e.message));
"""


@dataclass
class Core:
    """The running core: its home folder, what it opened, and the server that serves the page."""

    home: Path
    port: int
    token: str
    chats: ChatService
    opened: list[Path] = field(default_factory=list)  # the folders the interface asked to open
    server: uvicorn.Server | None = None
    reviews: ReviewService | None = None
    pulls: PullWatcher | None = None  # the pull requests Meitapo merges when ready (set when a check asks for it)
    previews: PreviewService | None = None  # the previews of what the model built (set when a check asks for it)

    def add_review(self, review: Review) -> None:
        """Puts a finished review into the core's review store, as a run would (it is saved and listed)."""
        assert self.reviews is not None
        self.reviews._reviews[review.id] = review
        self.reviews._save(review)

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True


def start_core(
    root: Path, *, sidebar: int = 236, list_width: int = 336, model_url: str | None = None,
    github: GithubService | None = None, jira: JiraService | None = None,
    pulls: Callable[[EventBus], PullWatcher] | None = None,
    previews: Callable[[EventBus], PreviewService] | None = None, size: int = 13,
    explainer: Callable[[EventBus], Explainer] | None = None, running: Watcher | None = None,
) -> Core:
    """A core with a home folder under `root`, serving the built interface; the widths are saved
    in its settings, as the interface's own edges keep them; `size`: the interface size setting (13 is the size it is
    drawn for, others zoom the whole page). `model_url`: a model server to draft
    with (none by default); `github`: the GitHub service (the real gh when none is given); `jira`: the Jira
    service (the real one when none is given: it reaches Jira only when the settings name a site and a token);
    `pulls`: makes the pull request watcher from the core's event bus (none by default; its thread is never started
    here: a check calls `core.pulls.tick()` when it wants a look, so nothing happens by itself);
    `previews`: makes the preview service from the core's event bus (none by default); `explainer`: the same for
    what explains commits; `running`: what looks at the programs and containers of a project."""
    if not (STATIC_DIR / "index.html").exists():
        raise SystemExit("the interface is not built: run `npm --prefix frontend run build` first")
    home = root / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True, exist_ok=True)
    settings = root / "settings.json"
    look = {"language": "en", "sidebar_width": sidebar, "list_width": list_width, "size": size}
    settings.write_text(json.dumps({"appearance": look}))
    bus = EventBus()
    runtime = ModelRuntime(bus)
    runtime._set(phase=Phase.READY, step="Ready")  # the checks need no model
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    chats = ChatService(
        bus, lambda: model_url, root=root / "chats", policy=lambda: policy,
        changes=ChangeLog(root / "changes"), language="English",
    )  # fmt: skip
    reviews = ReviewService(
        bus, lambda: model_url, policy=lambda: policy, changes=ChangeLog(root / "changes"),
        root=root / "reviews", language="English",
    )  # fmt: skip
    core = Core(home=home, port=free_port(), token=new_token(), chats=chats, reviews=reviews)
    core.pulls = pulls(bus) if pulls else None
    core.previews = previews(bus) if previews else None
    app = create_app(
        AppContext(
            bus=bus, runtime=runtime, chats=chats, token=core.token, port=core.port, static_dir=STATIC_DIR,
            settings_path=settings, open_folder=core.opened.append, github=github or GithubService(), reviews=reviews,
            jira=jira or JiraService(account=lambda: account_of(load_settings(settings).jira)), pulls=core.pulls,
            previews=core.previews, explainer=explainer(bus) if explainer else None, running=running,
        )  # fmt: skip
    )
    core.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=core.port, log_level="warning"))
    threading.Thread(target=core.server.run, name="core", daemon=True).start()
    deadline = time.time() + 15
    while not core.server.started:
        if time.time() > deadline:
            raise SystemExit("the core did not start")
        time.sleep(0.05)
    return core


def settle(seconds: float) -> None:
    """Lets the window work (animations, repaints) for a while."""
    end = time.time() + seconds
    while time.time() < end:
        MAIN.iteration(False)
        time.sleep(0.02)


def pump_until(predicate, timeout: float, what: str = "") -> None:
    deadline = time.time() + timeout
    while not predicate():
        if time.time() > deadline:
            raise TimeoutError(what)
        MAIN.iteration(False)
        time.sleep(0.01)


class Window:
    """A private WebKitGTK window of the given size, offscreen (nothing is shown on screen)."""

    def __init__(self, width: int = 1180, height: int = 760) -> None:
        manager = WebKit2.UserContentManager()
        manager.add_script(
            WebKit2.UserScript(
                PROBE, WebKit2.UserContentInjectedFrames.TOP_FRAME, WebKit2.UserScriptInjectionTime.START, None, None
            )
        )
        self.view = WebKit2.WebView(web_context=WebKit2.WebContext.new_ephemeral(), user_content_manager=manager)
        self.window = Gtk.OffscreenWindow()
        self.window.set_default_size(width, height)
        self.window.add(self.view)
        self.window.show_all()

    def close(self) -> None:
        self.window.destroy()

    def open(self, core: Core, chat_id: str = "") -> None:
        """Loads the interface, at a chat when one is given. A query makes it a new page: a change of
        the fragment alone is not a load, and the page would keep its old state."""
        loaded: dict = {}

        def changed(_view, event) -> None:
            if event == WebKit2.LoadEvent.FINISHED:
                loaded["ok"] = True

        handler = self.view.connect("load-changed", changed)
        url = f"http://127.0.0.1:{core.port}/?open={chat_id or 'home'}#token={core.token}"
        if chat_id:
            url += f"&chat={chat_id}"
        self.view.load_uri(url)
        pump_until(lambda: "ok" in loaded, 20, url)
        self.view.disconnect(handler)
        self.until("!!document.querySelector('.app')")  # the splash gives way to the window once connected
        if chat_id:
            self.until("!!document.querySelector('section.work header .round')")

    def load(self, url: str) -> None:
        """Loads any address: a page that is not the interface (a preview's own page, in a window of its own)."""
        loaded: dict = {}

        def changed(_view, event) -> None:
            if event == WebKit2.LoadEvent.FINISHED:
                loaded["ok"] = True

        handler = self.view.connect("load-changed", changed)
        self.view.load_uri(url)
        pump_until(lambda: "ok" in loaded, 20, url)
        self.view.disconnect(handler)

    def ev(self, expr: str):
        """The value of a JavaScript expression, as JSON."""
        box: dict = {}

        def done(obj, res, _data) -> None:
            try:
                box["v"] = obj.run_javascript_finish(res).get_js_value().to_string()
            except GLib.Error as error:
                box["e"] = error.message

        self.view.run_javascript(f"JSON.stringify(({expr}) ?? null)", None, done, None)
        pump_until(lambda: bool(box), 15, expr)
        if "e" in box:
            raise RuntimeError(f"{box['e']} in: {expr}")
        return json.loads(box["v"])

    def until(self, expr: str, timeout: float = 12.0):
        """Waits until the expression is true, and returns its value."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            MAIN.iteration(False)
            value = self.ev(expr)
            if value:
                return value
            time.sleep(0.05)
        raise TimeoutError(expr)

    def snap(self, path: Path) -> None:
        """A PNG of the visible window, after the open animations have ended."""
        settle(0.9)
        box: dict = {}

        def done(obj, res, _data) -> None:
            box["s"] = obj.get_snapshot_finish(res)

        self.view.get_snapshot(WebKit2.SnapshotRegion.VISIBLE, WebKit2.SnapshotOptions.NONE, None, done, None)
        pump_until(lambda: "s" in box, 15, str(path))
        path.parent.mkdir(parents=True, exist_ok=True)
        box["s"].write_to_png(str(path))

    def click_text(self, selector: str, text: str) -> bool:
        """Clicks the first element matching the selector whose text is exactly `text`."""
        return self.ev(
            f"(() => {{ const el = [...document.querySelectorAll({json.dumps(selector)})]"
            f".find((b) => b.textContent.trim() === {json.dumps(text)}); if (!el) return false; el.click(); return true; }})()"
        )

    def labels(self) -> list[str]:
        """The labels of the open menu's items."""
        return self.ev("[...document.querySelectorAll('[role=menuitem]')].map((b) => b.textContent.trim())")

    def set_field(self, selector: str, value: str) -> None:
        """Types into a field the way the user does: its value, then the input event the bindings use."""
        self.ev(
            f"(() => {{ const el = document.querySelector({json.dumps(selector)}); el.value = {json.dumps(value)};"
            " el.dispatchEvent(new Event('input', { bubbles: true })); return true; })()"
        )

    def problems(self) -> list[str]:
        """Content-policy violations and script errors the page reported."""
        return self.ev("window.__problems")

    def width_of(self, selector: str) -> float:
        return self.ev(f"document.querySelector({json.dumps(selector)})?.getBoundingClientRect().width ?? -1")


@dataclass
class Report:
    """The checks of one script: printed as they run, counted at the end."""

    results: list[tuple[str, bool]] = field(default_factory=list)

    def check(self, name: str, ok: bool, detail: str = "") -> None:
        self.results.append((name, bool(ok)))
        print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""), flush=True)

    def finish(self) -> int:
        passed = sum(ok for _, ok in self.results)
        print(f"\n{passed} of {len(self.results)} checks passed", flush=True)
        return 0 if passed == len(self.results) else 1
