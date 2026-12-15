"""Run Meitapo as a desktop app: the local API server plus a native window.

The window is the system's own web view (WebKitGTK on Linux, WebView2 on
Windows, WKWebView on macOS) showing the bundled interface — no browser,
no network. Closing the window stops the model and frees its memory.
"""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import uvicorn

from meitapo.app.folders import open_in_file_manager
from meitapo.app.github import GithubService
from meitapo.app.jira import JiraService, account_of
from meitapo.app.market import ModelMarket
from meitapo.app.notifier import Notifier, dbus_listen
from meitapo.app.pulls import PullWatcher
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import AppContext, create_app, new_token
from meitapo.engines.server import DEFAULT_HOST, free_port
from meitapo.agent.changes import ChangeLog
from meitapo.agent.tools import system_language
from meitapo.review.service import ReviewService
from meitapo.agent import permissions
from meitapo.agent.mcp import McpHub
from meitapo.agent.permissions import CommandRule
from meitapo.agent.workspace import Policy, Workspace
from meitapo.paths import data_dir
from meitapo.settings import Settings, load_settings, update_settings

if TYPE_CHECKING:
    import webview

STATIC_DIR = Path(__file__).parent / "static"
# Present only in a source checkout: <repo>/frontend
FRONTEND_DIR = Path(__file__).resolve().parents[3] / "frontend"
ICON_SVG = Path(__file__).parent / "icon.svg"


class AppError(RuntimeError):
    pass


def ensure_interface() -> None:
    """Build the interface on first run from a source checkout (needs Node.js)."""
    if (STATIC_DIR / "index.html").exists():
        return
    if not (FRONTEND_DIR / "package.json").exists():
        raise AppError("the interface files are missing from this installation")
    npm = shutil.which("npm")
    if npm is None:
        raise AppError("the interface is not built yet and Node.js (npm) is not installed to build it")
    print("Building the interface (first run only)...", flush=True)
    install = "ci" if (FRONTEND_DIR / "package-lock.json").exists() else "install"
    for args in ([npm, install, "--no-audit", "--no-fund"], [npm, "run", "build"]):
        if subprocess.run(args, cwd=FRONTEND_DIR).returncode != 0:
            raise AppError(f"building the interface failed: {' '.join(args[1:])}")


def run(*, window: bool = True, port: int | None = None, debug: bool = False) -> int:
    ensure_interface()
    bus = EventBus()
    runtime = ModelRuntime(bus)
    language = system_language()
    changes = ChangeLog()
    hub = McpHub(
        lambda: load_settings().mcp_servers, data_dir() / "logs", on_change=lambda: bus.publish("mcp", servers=hub.status())
    )
    threading.Thread(target=hub.refresh, name="meitapo-mcp", daemon=True).start()  # servers start meanwhile
    chats = ChatService(
        bus,
        lambda: runtime.base_url,
        policy=_policy,
        trust=lambda folder: _trust(bus, folder),
        command_rules=lambda: load_settings().command_rules,
        hooks=lambda: load_settings().hooks,
        keep_rules=lambda rules: _keep_rules(bus, rules),
        mcp_hub=hub,
        keep_mcp_tool=lambda server, tool: _keep_mcp_tool(bus, hub, server, tool),
        language=language,
        changes=changes,
        search_key=lambda: load_settings().search_key,
        about=runtime.about,
        user_instructions=lambda: load_settings().instructions,
        context=runtime.context,
        supervise=True,
        resume_interrupted=True,
        name_chats=True,
        reviewer=runtime.review_session,
    )
    reviews = ReviewService(bus, lambda: runtime.base_url, policy=_policy, changes=changes, language=language)
    port = port or free_port()
    token = new_token()
    picker = FolderPicker()
    notifier = Notifier(on_click=lambda chat_id: _revealed(bus, picker, chat_id))
    github = GithubService()
    pulls = PullWatcher(data_dir() / "pulls.json", program=github.program, bus=bus)
    app = create_app(
        AppContext(
            bus=bus, runtime=runtime, chats=chats, token=token, port=port, static_dir=STATIC_DIR, reviews=reviews,
            pick_folder=picker if window else None, pick_model=picker.model_file if window else None,
            mcp=hub, market=ModelMarket(runtime, bus), notify=notifier, open_folder=open_in_file_manager,
            github=github, pulls=pulls,
            jira=JiraService(account=lambda: account_of(load_settings().jira)),
        )  # fmt: skip
    )

    server = uvicorn.Server(uvicorn.Config(app, host=DEFAULT_HOST, port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, name="meitapo-api", daemon=True)
    thread.start()
    deadline = time.monotonic() + 15
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise AppError("the local API server did not start")
        time.sleep(0.05)

    runtime.start()
    pulls.start()
    url = f"http://{DEFAULT_HOST}:{port}/#token={token}"
    try:
        if window:
            dbus_listen(notifier.clicked)  # on the main thread: the window's loop delivers the click
            _open_window(url, picker, debug=debug)
        else:
            print(f"Meitapo is running. Open this address in the window or a browser:\n  {url}")
            print("Press Ctrl-C to stop.", flush=True)
            while thread.is_alive():
                time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        pulls.close()
        hub.close()
        runtime.stop()
        server.should_exit = True
        thread.join(timeout=5)
    return 0


def _policy() -> Policy:
    return Policy(home=Path.home().resolve(), trusted=load_settings().workspaces, private=(data_dir().resolve(),))


def _trust(bus: EventBus, folder: Path) -> None:
    """The user allowed a folder "always": remember it as trusted."""
    def add(settings: Settings) -> Settings:
        if any(Path(ws.path).resolve() == folder for ws in settings.workspaces):
            return settings
        return settings.model_copy(update={"workspaces": (*settings.workspaces, Workspace(path=str(folder)))})

    settings = update_settings(add)
    bus.publish("settings", settings=settings.view())


def _keep_rules(bus: EventBus, rules: Sequence[CommandRule]) -> None:
    """The user allowed a command "always": remember its rules."""
    settings = update_settings(
        lambda current: current.model_copy(
            update={"command_rules": permissions.with_rules(current.command_rules, rules)}
        )
    )
    bus.publish("settings", settings=settings.view())


def _keep_mcp_tool(bus: EventBus, hub: McpHub, server: str, tool: str) -> None:
    """The user allowed an MCP tool "always": it runs without asking from now on."""

    def add(settings: Settings) -> Settings:
        servers = tuple(
            s.model_copy(update={"allowed": (*s.allowed, tool)}) if s.name == server and tool not in s.allowed else s
            for s in settings.mcp_servers
        )
        return settings.model_copy(update={"mcp_servers": servers})

    settings = update_settings(add)
    bus.publish("settings", settings=settings.view())
    hub.refresh()  # the running server's `allowed` follows


def _revealed(bus: EventBus, picker: FolderPicker, chat_id: str) -> None:
    """A click on a task's notification: the window comes up, and the task is shown (the
    interface reveals it on the event)."""
    window = picker.window
    if window is not None:
        window.restore()
        window.show()
    bus.publish("reveal", chat_id=chat_id)


def _open_window(url: str, picker: FolderPicker, *, debug: bool) -> None:
    import webview  # imported late: only the desktop mode needs GTK/Qt

    window = webview.create_window(
        "Meitapo",
        url,
        width=1280,
        height=840,
        min_size=(860, 580),
        background_color="#16181d",
        text_select=True,
    )
    picker.window = window
    webview.start(gui=_gui(), debug=debug, private_mode=True)


class FolderPicker:
    """The window's own folder dialog, opened by the core when the interface asks
    (POST /api/pick-folder). Not pywebview's JavaScript bridge: it builds its functions
    with `new Function`, which the page's content policy rightly forbids, so the bridge
    never appeared and the interface fell back to a bare text prompt."""

    window: webview.Window | None = None  # set once the window exists

    def __call__(self, start: str = "") -> str | None:
        import webview

        if self.window is None:
            return None
        folder = Path(start).expanduser() if start.strip() else Path.home()
        while not folder.is_dir() and folder != folder.parent:
            folder = folder.parent  # the nearest folder that exists (a new project's parent)
        dialog = getattr(getattr(webview, "FileDialog", None), "FOLDER", None) or webview.FOLDER_DIALOG
        # Safe from the API's thread: pywebview runs the dialog on the window's thread and waits.
        chosen = self.window.create_file_dialog(dialog, directory=str(folder))
        return str(chosen[0]) if chosen else None

    def model_file(self) -> str | None:
        """A .gguf file the user picks (part 1 of a split model)."""
        import webview

        if self.window is None:
            return None
        dialog = getattr(getattr(webview, "FileDialog", None), "OPEN", None) or webview.OPEN_DIALOG
        start = Path.home() / "Downloads"
        chosen = self.window.create_file_dialog(
            dialog, directory=str(start if start.is_dir() else Path.home()), file_types=("GGUF (*.gguf)",)
        )
        return str(chosen[0]) if chosen else None


def _gui() -> Literal["gtk"] | None:
    """On Linux use GTK + WebKitGTK when present: it is lighter than Qt WebEngine,
    and pywebview would otherwise try Qt first on KDE and print an error."""
    if sys.platform.startswith("linux") and importlib.util.find_spec("gi") is not None:
        return "gtk"
    return None  # pywebview's default for the platform


# --------------------------------------------------------------------------
# Desktop integration


def install_shortcut() -> Path:
    """Add Meitapo to the desktop's application menu (Linux, freedesktop)."""
    if not sys.platform.startswith("linux"):
        raise AppError("shortcuts are only created on Linux so far")
    share = Path.home() / ".local" / "share"
    icon = share / "icons" / "hicolor" / "scalable" / "apps" / "meitapo.svg"
    icon.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ICON_SVG, icon)
    launcher = Path(sys.argv[0]).resolve()
    entry = share / "applications" / "meitapo.desktop"
    entry.parent.mkdir(parents=True, exist_ok=True)
    entry.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Meitapo\n"
        "GenericName=Local AI assistant\n"
        "Comment=Chat and work with AI models that run on this computer\n"
        f"Exec={launcher} app\n"
        "Icon=meitapo\n"
        "Terminal=false\n"
        "Categories=Utility;Development;\n"
        "StartupNotify=true\n"
    )
    return entry
