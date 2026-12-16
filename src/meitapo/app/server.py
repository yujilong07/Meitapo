"""The local API the window talks to: REST for commands, a WebSocket for events.

It listens on 127.0.0.1 only, and every request must carry the session
token the window received at launch. Web pages in a browser cannot read
that token, and the Host and Origin checks stop DNS-rebinding tricks, so
no website can drive Meitapo — which matters once the agent can edit files.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import secrets
from contextlib import asynccontextmanager
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypeVar

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from meitapo import __version__
from meitapo.agent.instructions import USER_LENGTH
from meitapo.agent import hooks as userhooks
from meitapo.agent import permissions
from meitapo.agent.mcp import McpHub, McpServer
from meitapo.agent.mcp import name_error as mcp_name_error
from meitapo.agent.mcp import split_command
from meitapo.agent.permissions import CommandRule
from meitapo.agent.workspace import Workspace
from meitapo.review.service import ReviewService
from meitapo.review.source import Mode, SourceError, Target
from meitapo.app import project_files
from meitapo.agent import issue_draft
from meitapo.app.chat import ChatError, ChatService
from meitapo.app.events import EventBus
from meitapo.app.github import GithubService
from meitapo.app.jira import JiraService
from meitapo.agent import toolchains
from meitapo.agent.guard import assess as command_risks
from meitapo.app.preview import Kind as PreviewKind
from meitapo.app.preview import PreviewService, has_page, suggest as suggest_preview
from meitapo.app.pulls import PullWatcher
from meitapo.app.market import ModelMarket
from meitapo.app.notifier import Kind
from meitapo.app.projects import ProjectError
from meitapo.app.runtime import ModelRuntime, RuntimeBusy
from meitapo.errors import Refusal
from meitapo.github.merge import Method
from meitapo.jira import api as jira_api
from meitapo.planner import SpeedPreference
from meitapo.settings import Appearance, Notifications, Settings, load_settings, update_settings

T = TypeVar("T")

log = logging.getLogger(__name__)

TOKEN_HEADER = "X-Meitapo-Token"
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self'; connect-src 'self' ws://127.0.0.1:* ws://localhost:*; object-src 'none'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)


@dataclass
class AppContext:
    bus: EventBus
    runtime: ModelRuntime
    chats: ChatService
    token: str
    port: int
    static_dir: Path
    settings_path: Path | None = None
    reviews: ReviewService | None = None
    # The window's folder dialog (start folder -> chosen folder or None); None without a window.
    pick_folder: Callable[[str], str | None] | None = None
    pick_model: Callable[[], str | None] | None = None  # its dialog for a .gguf file, the same way
    mcp: McpHub | None = None  # the MCP servers the user added, running
    market: ModelMarket | None = None  # the model store
    github: GithubService | None = None  # GitHub issues through the gh program (app/github.py)
    jira: JiraService | None = None  # Jira Cloud issues through its REST API (app/jira.py)
    pulls: PullWatcher | None = None  # the pull requests Meitapo merges when they are ready (app/pulls.py)
    previews: PreviewService | None = None  # the previews of what the model built, running (app/preview.py)
    # The system's notification (title, body, key, kind, sound -> shown); None where it is not wanted (tests).
    notify: Callable[[str, str, str, Kind, bool], bool] | None = None
    # Shows a project's folder in the file manager (app/folders.py); None where there is no desktop (tests).
    open_folder: Callable[[Path], None] | None = None


class SendRequest(BaseModel):
    text: str
    thinking: bool | None = None  # None: use the saved setting


class DownloadRequest(BaseModel):
    repo: str
    quant: str


class ImportModelRequest(BaseModel):
    path: str = Field(max_length=4096)


class RemoveModelRequest(BaseModel):
    id: str
    quant: str


# The store's refusals and the HTTP status each answers with.
_MARKET_STATUS = {
    "market.offline": 502, "market.not_found": 404, "market.bad_repo": 400, "market.busy": 409,
    "market.in_use": 409, "market.ollama": 409, "market.preparing": 409, "market.not_installed": 404, "market.no_download": 404, "market.not_ready": 409,
    "market.import_missing": 404, "market.import_parts": 404, "market.other_app": 409,
}  # fmt: skip


class IssueRequest(BaseModel):
    title: str
    body: str


class PullRequestBody(BaseModel):
    """What the pull request sheet sends when the user approves it."""

    title: str
    body: str
    branch: str
    base: str
    files: list[str] = []  # none, with the branch already checked out: push it and open the pull request
    auto_merge: bool = False  # Meitapo merges it once the checks pass (decision 99): the user's tick in the sheet
    merge_method: Method = "squash"


class PreviewRequest(BaseModel):
    """What the preview sheet sends when the user presses "start": a static site, or a start command they
    chose (the press is the approval). The service refuses what cannot be started, with a code."""

    kind: PreviewKind
    command: str = ""


class PreviewGuessRequest(BaseModel):
    """`asked`: the user pressed for the model's answer; else the sheet asks as it opens."""

    asked: bool = False


class PreviewFixRequest(BaseModel):
    """The words of the task that fixes a preview, written by the interface in the user's language; the command
    that checks it is the preview's own, never the request's."""

    text: str
    thinking: bool | None = None  # None: use the saved setting


class JiraIssueRequest(BaseModel):
    title: str
    body: str
    project: str = ""  # the project key the sheet names; "" keeps the one in the settings


# The GitHub service's refusals that are not the user's input: a download or a gh failure is 502.
# What the user chose that cannot work (a branch name, a file) is 422; a state of the repository is 409.
_GITHUB_STATUS = {
    "github.download_failed": 502, "github.failed": 502, "github.push_failed": 502,
    "github.bad_branch": 422, "github.bad_file": 422, "github.secret_file": 422, "github.no_changes": 422,
    "github.title_empty": 422, "github.title_long": 422, "github.body_long": 422,
    "github.pull_unknown": 404, "github.pull_not_ready": 409, "github.pull_watching": 409,
}  # fmt: skip
# The preview's refusals: a preview that is not there is 404, a state it is in is 409, what the user chose is 422.
_PREVIEW_STATUS = {
    "preview.unavailable": 404, "preview.unknown": 404,
    "preview.not_running": 409, "preview.running": 409, "preview.too_many": 409,
    "preview.bad_command": 422, "preview.no_folder": 422, "preview.no_page": 422,
}  # fmt: skip
# Jira's refusals: what Jira or its network did is 502 (a rejection too); what the user typed is 422.
_JIRA_STATUS = {
    "jira.unreachable": 502, "jira.failed": 502, "jira.rejected": 502, "jira.unauthorized": 502,
    "jira.no_project": 404, "jira.not_configured": 409, "jira.no_issue_type": 409,
    "jira.bad_site": 422, "jira.bad_project": 422, "jira.title_empty": 422, "jira.title_long": 422,
    "jira.body_long": 422,
}  # fmt: skip


class ChooseRequest(BaseModel):
    id: str
    quant: str


class JiraPatch(BaseModel):
    """Jira's settings as the window sends them: a field left out keeps its value; "" removes it."""

    site: str | None = None
    email: str | None = None
    token: str | None = None  # never sent back: the settings say only whether one is set
    project: str | None = None


class SettingsPatch(BaseModel):
    thinking: bool | None = None
    speed: SpeedPreference | None = None  # applies when the model restarts (/api/runtime/restart)
    share: Literal[100, 75, 50, 25] | None = None  # planner.SHARES; applies on restart too
    appearance: Appearance | None = None
    notifications: Notifications | None = None
    search_key: str | None = None  # "" removes the key
    instructions: str | None = Field(default=None, max_length=USER_LENGTH)  # "" removes them
    jira: JiraPatch | None = None


class WorkspacesRequest(BaseModel):
    workspaces: list[Workspace]


class CommandRuleRequest(BaseModel):
    """A rule as the window sends it: strict (a mistyped `efect` must not save an allow rule)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    pattern: str = Field(max_length=permissions.PATTERN_CHARS + 50)
    effect: permissions.Effect = "allow"
    folder: str = ""


class McpServerRequest(BaseModel):
    """An MCP server as the window sends it: the command as typed, the environment as
    KEY=VALUE lines."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(max_length=32)
    command: str = Field(max_length=2000)
    env: str = Field(default="", max_length=20000)


class McpNameRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    enabled: bool | None = None  # for /enable
    tool: str = ""  # for /forget: a tool no longer allowed "always"


class HookRequest(BaseModel):
    """A hook as the window sends it: strict (a mistyped field must not save a hook that
    runs where it was not meant to)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event: userhooks.Event
    command: str = Field(max_length=userhooks.COMMAND_CHARS + 50)
    folder: str = Field(max_length=4096)
    match: str = Field(default="", max_length=userhooks.MATCH_CHARS + 50)


class RemoveRuleRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pattern: str
    folder: str = ""


class ReviewRequest(BaseModel):
    folder: str
    mode: Mode = "working"
    base: str | None = None


class FixDecision(BaseModel):
    approve: bool


class ContractRequest(BaseModel):
    changes: bool
    done_when: list[str] = Field(max_length=6)


class DecisionRequest(BaseModel):
    decision: Literal["approve", "reject", "always", "rule"]


class NotifyRequest(BaseModel):
    """A notification the window asks the system for (decision 71), in the user's language."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=500)
    body: str = Field(default="", max_length=2000)
    key: str = Field(default="", max_length=64)  # the task's chat: a later one replaces it
    kind: Kind = "done"
    sound: bool = False  # with the system's sound: the window is not in front to play its own


class PickRequest(BaseModel):
    start: str = ""  # the folder the dialog opens in (else home)


class ProjectRequest(BaseModel):
    folder: str
    name: str = ""


class ChatPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(max_length=1000)


class ProjectPatch(BaseModel):
    name: str


class MemoryRequest(BaseModel):
    text: str  # the whole project memory, as the user saved it


class FeatureRequest(BaseModel):
    title: str
    details: str = ""


class SplitRequest(BaseModel):
    request: str


class FeaturePatch(BaseModel):
    title: str | None = None
    details: str | None = None
    done: bool | None = None


class StartRequest(BaseModel):
    thinking: bool | None = None  # None: use the saved setting


def new_token() -> str:
    return secrets.token_urlsafe(32)


def _memory_view(memory: project_files.Memory) -> dict:
    return {"path": memory.shown, "text": memory.text, "exists": memory.exists}


def _project_refusal(exc: ProjectError) -> HTTPException:
    """A project's refusal as an HTTP error: a missing project is 404, anything else 409."""
    return _refuse(404 if exc.code == "project.missing" else 409, str(exc), exc.code, **exc.params)


def _refuse(status: int, message: str, code: str, **params: object) -> HTTPException:
    """An HTTP error whose cause is a Refusal: answered with its code (see `refused`)."""
    error = HTTPException(status, message)
    error.__cause__ = Refusal(message, code, **params)
    return error


def _check_jira_patch(patch: JiraPatch) -> None:
    """A site or a project key that cannot be used is refused when it is saved, not at the first issue."""
    try:
        if patch.site:
            jira_api.check_site(patch.site)
        if patch.project:
            jira_api.check_project(patch.project)
    except Refusal as exc:
        raise _refuse(422, str(exc), exc.code, **exc.params) from exc


def create_app(ctx: AppContext) -> FastAPI:
    allowed_hosts = {f"127.0.0.1:{ctx.port}", f"localhost:{ctx.port}"}
    allowed_origins = {f"http://{h}" for h in allowed_hosts}

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        ctx.bus.bind(asyncio.get_running_loop())
        yield

    app = FastAPI(title="Meitapo", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(StarletteHTTPException)
    async def refused(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """An error as FastAPI answers it, plus the code and values the interface needs to
        say it in the user's language, when the cause is a Refusal (meitapo/errors.py)."""
        body: dict = {"detail": exc.detail}
        cause = exc.__cause__
        while cause is not None and not (isinstance(cause, Refusal) and cause.code):
            cause = cause.__cause__  # a ChatError raised from a ChangeError: the change's code
        if isinstance(cause, Refusal):
            body |= {"code": cause.code, "params": cause.params}
        return JSONResponse(body, status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"detail": "bad host"}, status_code=403)
        if request.url.path.startswith("/api/") and not secrets.compare_digest(
            request.headers.get(TOKEN_HEADER, ""), ctx.token
        ):
            return JSONResponse({"detail": "bad token"}, status_code=403)
        origin = request.headers.get("origin")
        if request.url.path.startswith("/api/") and origin is not None and origin not in allowed_origins:
            return JSONResponse({"detail": "bad origin"}, status_code=403)  # as the WebSocket checks it
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Not "no-referrer": by the Fetch standard a same-origin POST then carries
        # "Origin: null" (Chromium's WebView2 follows it), which the Origin check above
        # refuses. "same-origin" sends nothing to any other site, as before.
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    # -- state ------------------------------------------------------------------

    # Every endpoint that touches chats, tasks, projects or reviews is `async def`: those
    # services are owned by the event loop (their asyncio tasks, futures, files). A plain
    # `def` runs in a worker thread, where create_task fails and cancel() / set_result()
    # are not safe ("Start" on a feature answered 500 and left the queue stuck).
    @app.get("/api/state")
    async def state() -> dict:
        settings = load_settings(ctx.settings_path)
        return {
            "version": __version__,
            "runtime": ctx.runtime.state.model_dump(mode="json"),
            "chats": ctx.chats.list(),
            "tasks": ctx.chats.tasks.views(),
            "tasks_revision": ctx.chats.tasks_revision,
            "projects": ctx.chats.project_views(),
            "reviews": ctx.reviews.list() if ctx.reviews else [],
            "settings": settings.view(),
            "mcp": ctx.mcp.status() if ctx.mcp else [],
            "pulls": ctx.pulls.views() if ctx.pulls else [],
            "previews": ctx.previews.views() if ctx.previews else [],
            "can_pick_folder": ctx.pick_folder is not None,
            "market": ctx.market.view() if ctx.market else {"downloads": []},
        }

    @app.patch("/api/settings")
    def patch_settings(patch: SettingsPatch) -> dict:
        # The fields themselves, not a dump: a nested model (appearance) stays a model.
        update = {name: value for name, value in patch if value is not None}
        for name in ("search_key", "instructions"):
            if name in update:
                update[name] = update[name].strip()
        jira = update.pop("jira", None)
        if jira is not None:
            _check_jira_patch(jira)

        def change(current: Settings) -> Settings:
            new = current.model_copy(update=update)
            if jira is None:
                return new
            fields = {name: value.strip() for name, value in jira.model_dump(exclude_none=True).items()}
            if fields.get("project"):
                fields["project"] = jira_api.check_project(fields["project"])  # saved as Jira writes it
            return new.model_copy(update={"jira": current.jira.model_copy(update=fields)})

        settings: Settings = update_settings(change, ctx.settings_path)
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    @app.post("/api/notify")
    def notify(req: NotifyRequest) -> dict:
        """The system's notification, asked by the window while it is not in front: a
        task ended or waits for the user (decision 71). A plain `def`: the system call
        runs in a worker thread."""
        if ctx.notify is None:
            return {"shown": False}
        return {"shown": ctx.notify(req.title, req.body, req.key, req.kind, req.sound)}

    @app.post("/api/pick-folder")
    def pick_folder(req: PickRequest) -> dict:
        """The window's own folder dialog; waits until the user chooses or cancels (a
        plain `def`: it runs in a worker thread, the server goes on meanwhile)."""
        if ctx.pick_folder is None:
            raise _refuse(404, "no window to show a folder dialog in", "folder.no_dialog")
        return {"path": ctx.pick_folder(req.start)}

    @app.put("/api/workspaces")
    def set_workspaces(req: WorkspacesRequest) -> dict:
        checked = []
        for ws in req.workspaces:
            path = Path(ws.path).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise _refuse(400, f"not a folder: {ws.path}", "folder.not_folder", path=ws.path)
            if path.resolve() == Path.home().resolve() or path.resolve() == Path("/"):
                raise _refuse(400, "share a specific folder, not the whole home folder or disk", "folder.too_wide")
            checked.append(Workspace(path=str(path.resolve()), access=ws.access))
        settings = update_settings(
            lambda current: current.model_copy(update={"workspaces": tuple(checked)}), ctx.settings_path
        )
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    # The user's rules for commands (agent/permissions.py), one at a time: each change is
    # made on the rules as saved, so a rule kept from a command card meanwhile is never
    # lost to a list the settings page sent before it saw it.
    @app.post("/api/command-rules")
    def add_command_rule(rule: CommandRuleRequest) -> dict:
        """Add a rule, or change the effect of the one with the same pattern and folder."""
        problem = permissions.pattern_error(rule.pattern)
        if problem is not None:
            raise _refuse(400, f"not a rule: {rule.pattern} ({problem})", "rule.bad_pattern", pattern=rule.pattern)
        folder = rule.folder
        # A folder already kept stays as it is, there or not (a project removed since).
        if folder and folder not in {kept.folder for kept in load_settings(ctx.settings_path).command_rules}:
            path = Path(folder).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise _refuse(400, f"not a folder: {folder}", "folder.not_folder", path=folder)
            folder = str(path.resolve())
        new = CommandRule(pattern=rule.pattern.strip(), effect=rule.effect, folder=folder)
        settings = update_settings(
            lambda current: current.model_copy(update={"command_rules": permissions.with_rules(current.command_rules, [new])}),
            ctx.settings_path,
        )
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    @app.post("/api/command-rules/remove")
    def remove_command_rule(req: RemoveRuleRequest) -> dict:
        settings = update_settings(
            lambda current: current.model_copy(
                update={"command_rules": permissions.without_rule(current.command_rules, req.pattern, req.folder)}
            ),
            ctx.settings_path,
        )
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    # The user's hooks (agent/hooks.py): only made here, never by the model, one at a time
    # on the hooks as saved.
    @app.post("/api/hooks")
    def add_hook(req: HookRequest) -> dict:
        folder = Path(req.folder).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise _refuse(400, f"not a folder: {req.folder}", "folder.not_folder", path=req.folder)
        hook = userhooks.Hook(
            event=req.event, command=req.command.strip(), folder=str(folder.resolve()), match=req.match.strip()
        )
        problem = userhooks.hook_error(hook)
        if problem is not None:
            raise _refuse(400, f"not a hook: {problem}", f"hook.{problem}")
        settings = update_settings(
            lambda current: current.model_copy(update={"hooks": userhooks.with_hook(current.hooks, hook)}),
            ctx.settings_path,
        )
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    @app.post("/api/hooks/remove")
    def remove_hook(req: HookRequest) -> dict:
        # As saved (no checks): a hook kept for a folder removed since can still go.
        gone = userhooks.Hook(event=req.event, command=req.command, folder=req.folder, match=req.match)
        settings = update_settings(
            lambda current: current.model_copy(update={"hooks": userhooks.without_hook(current.hooks, gone)}),
            ctx.settings_path,
        )
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    # -- MCP servers (agent/mcp.py): only the user adds them, here ---------------------

    def _servers_changed(settings: Settings) -> dict:
        ctx.bus.publish("settings", settings=settings.view())
        if ctx.mcp is not None:
            ctx.mcp.refresh()
        return settings.view()

    def _change_server(name: str, change: Callable[[McpServer], McpServer | None]) -> dict:
        def apply(current: Settings) -> Settings:
            if not any(server.name == name for server in current.mcp_servers):
                raise _refuse(404, f"no MCP server {name}", "mcp.missing", name=name)
            servers = [change(server) if server.name == name else server for server in current.mcp_servers]
            return current.model_copy(update={"mcp_servers": tuple(s for s in servers if s is not None)})

        return _servers_changed(update_settings(apply, ctx.settings_path))

    @app.post("/api/mcp-servers")
    def add_mcp_server(req: McpServerRequest) -> dict:
        name = req.name.strip()
        if mcp_name_error(name):
            raise _refuse(400, f"not a server name: {name}", "mcp.bad_name", name=name)
        try:
            command = tuple(split_command(req.command))
        except ValueError as exc:  # no `from exc`: the Refusal is the cause the window reads
            raise _refuse(400, f"the command cannot be read: {exc}", "mcp.no_command")  # noqa: B904
        if not command:
            raise _refuse(400, "no command", "mcp.no_command")
        env: dict[str, str] = {}
        for line in req.env.splitlines():
            if not line.strip():
                continue
            key, equals, value = line.strip().partition("=")
            if not equals or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key.strip()):
                raise _refuse(400, f"not KEY=VALUE: {key}", "mcp.bad_env", line=key.strip()[:40])
            env[key.strip()] = value
        server = McpServer(name=name, command=command, env=env)

        def apply(current: Settings) -> Settings:
            if any(s.name == name for s in current.mcp_servers):
                raise _refuse(409, f"an MCP server is already named {name}", "mcp.exists", name=name)
            return current.model_copy(update={"mcp_servers": (*current.mcp_servers, server)})

        return _servers_changed(update_settings(apply, ctx.settings_path))

    @app.post("/api/mcp-servers/remove")
    def remove_mcp_server(req: McpNameRequest) -> dict:
        return _change_server(req.name, lambda server: None)

    @app.post("/api/mcp-servers/enable")
    def enable_mcp_server(req: McpNameRequest) -> dict:
        return _change_server(req.name, lambda server: server.model_copy(update={"enabled": bool(req.enabled)}))

    @app.post("/api/mcp-servers/forget")
    def forget_mcp_tool(req: McpNameRequest) -> dict:
        """A tool allowed "always" is asked about again."""
        return _change_server(
            req.name, lambda server: server.model_copy(update={"allowed": tuple(t for t in server.allowed if t != req.tool)})
        )

    @app.post("/api/mcp-servers/restart")
    def restart_mcp_server(req: McpNameRequest) -> dict:
        if ctx.mcp is not None:
            ctx.mcp.restart(req.name)
        return {"mcp": ctx.mcp.status() if ctx.mcp else []}

    # -- model store ----------------------------------------------------------------
    # Plain `def`s: they wait on the network or the disk in a worker thread.

    def _market() -> ModelMarket:
        if ctx.market is None:
            raise _refuse(404, "no model store", "market.not_ready")
        return ctx.market

    def _store_call(action: Callable[[], T]) -> T:
        try:
            return action()
        except Refusal as exc:
            raise _refuse(_MARKET_STATUS.get(exc.code, 400), str(exc), exc.code, **exc.params) from exc

    @app.get("/api/market/recommended")
    def market_recommended() -> dict:
        return {"offers": _store_call(lambda: _market().recommended())}

    @app.get("/api/market/installed")
    def market_installed() -> dict:
        return {"offers": _store_call(lambda: _market().installed())}

    @app.get("/api/market/search")
    def market_search(q: str = "") -> dict:
        return {"results": _store_call(lambda: _market().search(q[:100]))}

    @app.get("/api/market/offer")
    def market_offer(repo: str) -> dict:
        return {"offer": _store_call(lambda: _market().offer(repo))}

    @app.post("/api/market/downloads")
    def market_download(req: DownloadRequest) -> dict:
        started = _store_call(lambda: _market().download(req.repo, req.quant))
        return {"download": started.model_dump(mode="json")}

    @app.post("/api/market/downloads/{download_id}/cancel")
    def market_cancel(download_id: str) -> dict:
        _store_call(lambda: _market().cancel(download_id))
        return {"ok": True}

    @app.post("/api/pick-model")
    def pick_model() -> dict:
        """The window's dialog for a .gguf file (a plain `def`, as for folders)."""
        if ctx.pick_model is None:
            raise _refuse(404, "no window to show a file dialog in", "folder.no_dialog")
        return {"path": ctx.pick_model()}

    @app.post("/api/market/import")
    def market_import(req: ImportModelRequest) -> dict:
        return {"offer": _store_call(lambda: _market().import_file(req.path))}

    @app.post("/api/market/remove")
    def market_remove(req: RemoveModelRequest) -> dict:
        _store_call(lambda: _market().remove(req.id, req.quant))
        return {"ok": True}

    # -- model runtime ------------------------------------------------------------

    @app.post("/api/runtime/choose")
    def choose(req: ChooseRequest) -> dict:
        try:
            ctx.runtime.choose(req.id, req.quant)
        except RuntimeBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/runtime/try-cuda")
    def try_cuda() -> dict:
        try:
            ctx.runtime.try_cuda()
        except RuntimeBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/runtime/restart")
    def restart() -> dict:
        """Plan and launch the model again, so changed settings apply. Never under a task:
        restarting would cut its answer off."""
        if any(task.active for task in ctx.chats.tasks.tasks):
            raise _refuse(409, "a task is running or queued; restart when it is done", "model.restart_busy")
        try:
            ctx.runtime.start()
        except RuntimeBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/runtime/retry")
    def retry() -> dict:
        try:
            ctx.runtime.start()
        except RuntimeBusy as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    # -- chats --------------------------------------------------------------------

    @app.post("/api/chats")
    async def create_chat() -> dict:
        return ctx.chats.create().model_dump(mode="json")

    @app.get("/api/chats/{chat_id}")
    async def get_chat(chat_id: str) -> dict:
        try:
            return ctx.chats.get(chat_id).model_dump(mode="json")
        except ChatError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.patch("/api/chats/{chat_id}")
    async def rename_chat(chat_id: str, req: ChatPatch) -> dict:
        try:
            chat = ctx.chats.rename(chat_id, req.title)
        except ChatError as exc:
            raise HTTPException(404 if exc.code == "chat.missing" else 409, str(exc)) from exc
        return chat.summary()

    @app.delete("/api/chats/{chat_id}")
    async def delete_chat(chat_id: str) -> dict:
        ctx.chats.delete(chat_id)
        return {"ok": True}

    @app.post("/api/chats/{chat_id}/messages")
    async def send(chat_id: str, req: SendRequest) -> dict:
        thinking = req.thinking if req.thinking is not None else load_settings(ctx.settings_path).thinking
        try:
            task = ctx.chats.send(chat_id, req.text, thinking=thinking)
        except ChatError as exc:
            raise HTTPException(409, str(exc)) from exc
        return task.view()

    @app.post("/api/chats/{chat_id}/tools/{call_id}")
    async def decide(chat_id: str, call_id: str, req: DecisionRequest) -> dict:
        try:
            ctx.chats.decide(chat_id, call_id, req.decision)
        except ChatError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/chats/{chat_id}/contract/{call_id}")
    async def edit_contract(chat_id: str, call_id: str, req: ContractRequest) -> dict:
        try:
            ctx.chats.edit_contract(chat_id, call_id, req.changes, req.done_when)
        except ChatError as exc:
            raise HTTPException(404 if exc.code == "chat.missing" else 409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/chats/{chat_id}/changes/{change_id}/undo")
    async def undo(chat_id: str, change_id: str) -> dict:
        try:
            ctx.chats.undo(chat_id, change_id)
        except ChatError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/tasks/{task_id}/cancel")
    async def cancel_task(task_id: str) -> dict:
        try:
            ctx.chats.cancel(task_id)
        except ChatError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/tasks/{task_id}/next")
    async def run_next_task(task_id: str) -> dict:
        try:
            return ctx.chats.run_next(task_id).view()
        except ChatError as exc:
            raise HTTPException(404 if exc.code == "task.missing" else 409, str(exc)) from exc

    @app.post("/api/tasks/{task_id}/resume")
    async def resume_task(task_id: str) -> dict:
        try:
            task = ctx.chats.resume(task_id)
        except ChatError as exc:
            raise HTTPException(404 if exc.code == "task.missing" else 409, str(exc)) from exc
        return task.view()

    @app.post("/api/chats/{chat_id}/stop")
    async def stop(chat_id: str) -> dict:
        ctx.chats.stop(chat_id)
        return {"ok": True}

    # -- projects -------------------------------------------------------------------

    @app.post("/api/projects")
    async def create_project(req: ProjectRequest) -> dict:
        try:
            return ctx.chats.new_project(req.folder, req.name).model_dump(mode="json")
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.patch("/api/projects/{project_id}")
    async def rename_project(project_id: str, req: ProjectPatch) -> dict:
        try:
            ctx.chats.rename_project(project_id, req.name)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.delete("/api/projects/{project_id}")
    async def delete_project(project_id: str) -> dict:
        try:
            ctx.chats.delete_project(project_id)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        if ctx.previews is not None:  # a removed project's preview does not run on without it
            await asyncio.to_thread(ctx.previews.stop_project, project_id)
        return {"ok": True}

    @app.get("/api/projects/{project_id}/memory")
    async def get_project_memory(project_id: str) -> dict:
        try:
            return _memory_view(ctx.chats.project_memory(project_id))
        except ProjectError as exc:
            raise _project_refusal(exc) from exc

    @app.put("/api/projects/{project_id}/memory")
    async def save_project_memory(project_id: str, req: MemoryRequest) -> dict:
        try:
            return _memory_view(ctx.chats.save_project_memory(project_id, req.text))
        except ProjectError as exc:
            raise _project_refusal(exc) from exc

    @app.get("/api/projects/{project_id}/skills")
    async def get_project_skills(project_id: str) -> dict:
        try:
            found = ctx.chats.project_skills(project_id)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        return {"skills": [{"name": s.name, "shown": s.shown, "description": s.description} for s in found]}

    @app.post("/api/projects/{project_id}/open")
    async def open_project_folder(project_id: str) -> dict:
        """Shows the project's folder in the file manager: a read of the project store and one
        process started, so it runs on the event loop with the other project routes."""
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        if ctx.open_folder is None:
            raise _refuse(404, "no file manager to open the folder with", "folder.no_viewer")
        try:
            ctx.open_folder(folder)
        except Refusal as exc:
            raise _refuse(409, str(exc), exc.code, **exc.params) from exc
        return {"ok": True}

    @app.post("/api/projects/{project_id}/chats")
    async def create_project_chat(project_id: str) -> dict:
        try:
            ctx.chats.projects.get(project_id)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        return ctx.chats.create(project=project_id).model_dump(mode="json")

    @app.post("/api/projects/{project_id}/features")
    async def create_feature(project_id: str, req: FeatureRequest) -> dict:
        try:
            return ctx.chats.new_feature(project_id, req.title, req.details).model_dump(mode="json")
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/projects/{project_id}/split")
    async def split_project(project_id: str, req: SplitRequest) -> dict:
        try:
            made = await ctx.chats.split_project(project_id, req.request)
        except ProjectError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"features": [feature.model_dump(mode="json") for feature in made]}

    @app.patch("/api/features/{feature_id}")
    async def update_feature(feature_id: str, req: FeaturePatch) -> dict:
        try:
            ctx.chats.update_feature(feature_id, req.title, req.details, req.done)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.delete("/api/features/{feature_id}")
    async def delete_feature(feature_id: str) -> dict:
        try:
            ctx.chats.delete_feature(feature_id)
        except ProjectError as exc:
            raise HTTPException(404, str(exc)) from exc
        return {"ok": True}

    @app.post("/api/features/{feature_id}/start")
    async def start_feature(feature_id: str, req: StartRequest) -> dict:
        thinking = req.thinking if req.thinking is not None else load_settings(ctx.settings_path).thinking
        try:
            return ctx.chats.start_feature(feature_id, thinking=thinking).view()
        except (ProjectError, ChatError) as exc:
            raise HTTPException(409, str(exc)) from exc

    # -- GitHub issues (app/github.py): a draft the user edits, then created on approval --

    def _github() -> GithubService:
        if ctx.github is None:
            raise _refuse(404, "no GitHub service", "github.not_ready")
        return ctx.github

    def _github_call(action: Callable[[], T]) -> T:
        try:
            return action()
        except Refusal as exc:
            raise _refuse(_GITHUB_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc

    @app.get("/api/github/status")
    async def github_status() -> dict:
        return (await asyncio.to_thread(_github().status)).model_dump(mode="json")

    # -- GitHub pull requests (decision 98): a draft the user edits, then a branch, a commit, a push --

    async def _pull_draft(project_id: str, request: str, changed: list[Path]) -> dict:
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        gh = _github()
        try:
            repo, code = await asyncio.to_thread(gh.repo_of, folder), ""
        except Refusal as exc:
            repo, code = "", exc.code
        state = await asyncio.to_thread(_github_call, lambda: gh.pull_state(folder, changed))
        chosen = [f.path for f in state.files if f.selected]
        diff = await asyncio.to_thread(gh.pull_diff, folder, chosen, state.base, state.resume, ctx.chats.pull_diff_limit())
        try:
            draft = await ctx.chats.draft_pull(request, chosen, diff)
        except ChatError as exc:
            raise _refuse(409, str(exc), exc.code, **exc.params) from exc
        branch = state.branch if state.resume else await asyncio.to_thread(gh.suggest_branch, folder, draft.title)
        return {
            "title": draft.title, "body": draft.body, "repo": repo, "repo_code": code,
            "scope": f"/projects/{project_id}", **state.model_dump(mode="json") | {"branch": branch},
        }  # fmt: skip

    @app.post("/api/tasks/{task_id}/pull/draft")
    async def draft_task_pull(task_id: str) -> dict:
        try:
            project_id, request, changed = ctx.chats.pull_source_task(task_id)
        except ChatError as exc:
            raise _refuse(404 if exc.code == "task.missing" else 409, str(exc), exc.code, **exc.params) from exc
        return await _pull_draft(project_id, request, changed)

    @app.post("/api/features/{feature_id}/pull/draft")
    async def draft_feature_pull(feature_id: str) -> dict:
        try:
            project_id, request, changed = ctx.chats.pull_source_feature(feature_id)
        except ProjectError as exc:
            raise _refuse(404 if exc.code in ("feature.missing", "project.missing") else 409, str(exc), exc.code, **exc.params) from exc
        return await _pull_draft(project_id, request, changed)

    @app.post("/api/projects/{project_id}/pulls")
    async def create_pull(project_id: str, req: PullRequestBody) -> dict:
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        if req.auto_merge and ctx.pulls is None:
            raise _refuse(404, "no pull request watcher", "github.not_ready")  # refused before anything is made
        made = await asyncio.to_thread(
            _github_call, lambda: _github().create_pull(folder, req.branch, req.base, req.files, req.title, req.body)
        )
        watch = None
        if req.auto_merge and ctx.pulls is not None:
            try:
                watch = ctx.pulls.watch(
                    repo=made.repo, number=made.number, url=made.url, title=req.title, branch=made.branch,
                    base=req.base.strip(), head=made.head, method=req.merge_method,
                )  # fmt: skip
            except (Refusal, ValueError):
                log.exception("the pull request was made but could not be watched")  # the answer still carries its address
        return made.model_dump(mode="json") | {"watch": watch.model_dump(mode="json", exclude={"failures"}) if watch else None}

    # -- Pull requests Meitapo merges when they are ready (decision 99) ---------------------------

    def _pulls() -> PullWatcher:
        if ctx.pulls is None:
            raise _refuse(404, "no pull request watcher", "github.not_ready")
        return ctx.pulls

    @app.get("/api/pulls")
    def list_pulls() -> dict:
        return {"pulls": _pulls().views()}

    @app.post("/api/pulls/{watch_id}/merge")
    async def merge_pull(watch_id: str) -> dict:
        watch = await asyncio.to_thread(_github_call, lambda: _pulls().merge_now(watch_id))
        return watch.model_dump(mode="json", exclude={"failures"})

    @app.post("/api/pulls/{watch_id}/stop")
    def stop_pull(watch_id: str) -> dict:
        return _github_call(lambda: _pulls().stop(watch_id)).model_dump(mode="json", exclude={"failures"})

    @app.delete("/api/pulls/{watch_id}")
    def forget_pull(watch_id: str) -> dict:
        _github_call(lambda: _pulls().forget(watch_id))
        return {"ok": True}

    # -- The preview of what the model built (app/preview.py, decision 101) --------------------------
    # The page it shows is untrusted code on a port of its own: it has no token, so none of these routes
    # answers it. Starting is the user's press in the sheet.

    def _previews() -> PreviewService:
        if ctx.previews is None:
            raise _refuse(404, "no previews here", "preview.unavailable")
        return ctx.previews

    def _preview_call(action: Callable[[], T]) -> T:
        try:
            return action()
        except Refusal as exc:
            raise _refuse(_PREVIEW_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc

    @app.get("/api/projects/{project_id}/preview")
    async def project_preview(project_id: str) -> dict:
        """What the sheet shows: what the project offers to start, the sandbox a command would run in, and the
        project's preview as it is."""
        previews = _previews()
        try:
            target = await asyncio.to_thread(ctx.chats.preview_target, project_id)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        offered = await asyncio.to_thread(suggest_preview, target.folder, target.worked)
        current = previews.of_project(project_id)
        return {
            "folder": target.shown,
            "suggestion": offered.model_dump(mode="json"),
            "has_page": await asyncio.to_thread(has_page, target.folder),
            "sandbox": "on" if target.confinement else "off",
            "sandbox_code": target.sandbox_code,
            "preview": current.model_dump(mode="json") if current else None,
        }

    @app.post("/api/projects/{project_id}/preview")
    async def start_preview(project_id: str, req: PreviewRequest) -> dict:
        previews = _previews()
        try:
            target = await asyncio.to_thread(ctx.chats.preview_target, project_id)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        started = await asyncio.to_thread(
            _preview_call,
            lambda: previews.start(
                project_id=project_id, title=target.title, folder=target.folder, shown=target.shown, kind=req.kind,
                command=req.command, confinement=target.confinement, sandbox_code=target.sandbox_code,
            ),
        )  # fmt: skip
        return started.model_dump(mode="json")

    @app.post("/api/projects/{project_id}/preview/guess")
    async def guess_preview_command(project_id: str, req: PreviewGuessRequest | None = None) -> dict:
        """The command the model reads out of the project's files, for the sheet to offer: nothing runs."""
        _previews()
        try:
            command = await ctx.chats.guess_start(project_id, asked=req is not None and req.asked)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        except ChatError as exc:
            raise _refuse(409, str(exc), exc.code, **exc.params) from exc
        return {"command": command, "risks": list(command_risks(command))}

    @app.get("/api/previews")
    def list_previews() -> dict:
        return {"previews": _previews().views()}

    @app.get("/api/previews/{preview_id}/log")
    def preview_log(preview_id: str) -> dict:
        previews = _previews()
        return _preview_call(lambda: {
            "log": previews.log(preview_id),
            "faults": [fault.model_dump(mode="json") for fault in previews.faults(preview_id)],
        })  # fmt: skip

    @app.get("/api/previews/{preview_id}/report")
    async def preview_report(preview_id: str) -> dict:
        report = await asyncio.to_thread(_preview_call, lambda: _previews().report(preview_id))
        return report.model_dump(mode="json")

    @app.post("/api/previews/{preview_id}/fix")
    async def fix_preview(preview_id: str, req: PreviewFixRequest) -> dict:
        """The user's press of "let the model fix it": a new task of the preview's project (decision 105)."""
        view = _preview_call(lambda: _previews().view(preview_id))
        # What checks the fix is how the preview runs: its command, or a plain server for a folder of pages.
        command = view.command or next(chain.start for chain in toolchains.toolchains() if chain.id == "web")
        thinking = req.thinking if req.thinking is not None else load_settings(ctx.settings_path).thinking
        reported = [f"{f.method} {f.path}" for f in _preview_call(lambda: _previews().faults(preview_id))]
        try:
            chat = ctx.chats.fix_preview(
                view.project_id, req.text, command, ran=bool(view.url), faults=reported, thinking=thinking
            )
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        except ChatError as exc:
            raise _refuse(409, str(exc), exc.code, **exc.params) from exc
        return chat.model_dump(mode="json")

    @app.post("/api/previews/{preview_id}/stop")
    async def stop_preview(preview_id: str) -> dict:
        return (await asyncio.to_thread(_preview_call, lambda: _previews().stop(preview_id))).model_dump(mode="json")

    @app.post("/api/previews/{preview_id}/open")
    async def open_preview(preview_id: str) -> dict:
        return (await asyncio.to_thread(_preview_call, lambda: _previews().reopen(preview_id))).model_dump(mode="json")

    @app.delete("/api/previews/{preview_id}")
    def forget_preview(preview_id: str) -> dict:
        _preview_call(lambda: _previews().forget(preview_id))
        return {"ok": True}

    # -- Jira issues (app/jira.py, decision 95): the same sheet, created on approval -----------

    def _jira() -> JiraService:
        if ctx.jira is None:
            raise _refuse(404, "no Jira service", "jira.not_ready")
        return ctx.jira

    @app.get("/api/jira/status")
    def jira_status() -> dict:
        return _jira().status().model_dump(mode="json")

    @app.post("/api/jira/issues")
    async def create_jira_issue(req: JiraIssueRequest) -> dict:
        try:
            made = await asyncio.to_thread(_jira().create_issue, req.title, req.body, req.project)
        except Refusal as exc:
            raise _refuse(_JIRA_STATUS.get(exc.code, 409), str(exc), exc.code, **exc.params) from exc
        return made.model_dump(mode="json")

    async def _draft_answer(folder: Path, draft: issue_draft.Draft, scope: str) -> dict:
        """The draft as the sheet shows it. `scope` is where the approved issue is created (its routes).
        A folder with no GitHub remote still gets its draft (a Jira issue needs no repository): the code
        says why there is no repository, and the GitHub sheet refuses with it."""
        try:
            repo, code = await asyncio.to_thread(_github().repo_of, folder), ""
        except Refusal as exc:
            repo, code = "", exc.code
        return {"title": draft.title, "body": draft.body, "repo": repo, "repo_code": code, "scope": scope}

    async def _project_draft_answer(project_id: str, draft: issue_draft.Draft) -> dict:
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        return await _draft_answer(folder, draft, f"/projects/{project_id}")

    @app.post("/api/tasks/{task_id}/issue/draft")
    async def draft_task_issue(task_id: str) -> dict:
        try:
            project_id, draft = await ctx.chats.draft_issue(task_id)
        except ChatError as exc:
            raise _refuse(404 if exc.code == "task.missing" else 409, str(exc), exc.code, **exc.params) from exc
        return await _project_draft_answer(project_id, draft)

    @app.post("/api/features/{feature_id}/issue/draft")
    async def draft_feature_issue(feature_id: str) -> dict:
        try:
            project_id, draft = await ctx.chats.draft_feature_issue(feature_id)
        except ProjectError as exc:
            raise _refuse(404 if exc.code in ("feature.missing", "project.missing") else 409, str(exc), exc.code, **exc.params) from exc
        except ChatError as exc:
            raise _refuse(409, str(exc), exc.code, **exc.params) from exc
        return await _project_draft_answer(project_id, draft)

    @app.post("/api/reviews/{review_id}/findings/{finding_id}/issue/draft")
    async def draft_finding_issue(review_id: str, finding_id: str) -> dict:
        try:
            draft = await reviews().draft_issue(review_id, finding_id, home=str(Path.home()))
            review = reviews().get(review_id)
        except SourceError as exc:
            missing = exc.code in ("review.missing", "review.finding_missing")
            raise _refuse(404 if missing else 409, str(exc), exc.code, **exc.params) from exc
        return await _draft_answer(Path(review.repo_path), draft, f"/reviews/{review_id}")

    @app.post("/api/projects/{project_id}/issues")
    async def create_issue(project_id: str, req: IssueRequest) -> dict:
        try:
            folder = ctx.chats.project_folder(project_id)
        except ProjectError as exc:
            raise _project_refusal(exc) from exc
        made = await asyncio.to_thread(_github_call, lambda: _github().create_issue(folder, req.title, req.body))
        return made.model_dump(mode="json")

    # -- code review ----------------------------------------------------------------

    def reviews() -> ReviewService:
        if ctx.reviews is None:
            raise _refuse(404, "code review is not available", "review.unavailable")
        return ctx.reviews

    @app.post("/api/reviews")
    async def start_review(req: ReviewRequest) -> dict:
        try:
            # On the event loop, which owns the review tasks; git runs in a worker thread.
            review = await reviews().start_async(req.folder, Target(mode=req.mode, base=req.base or None))
        except SourceError as exc:
            raise HTTPException(409, str(exc)) from exc
        return review.model_dump(mode="json")

    @app.get("/api/reviews/{review_id}")
    async def get_review(review_id: str) -> dict:
        try:
            return reviews().get(review_id).model_dump(mode="json")
        except SourceError as exc:
            raise HTTPException(404, str(exc)) from exc

    @app.post("/api/reviews/{review_id}/issues")
    async def create_review_issue(review_id: str, req: IssueRequest) -> dict:
        try:
            review = reviews().get(review_id)
        except SourceError as exc:
            raise _refuse(404, str(exc), exc.code, **exc.params) from exc
        made = await asyncio.to_thread(_github_call, lambda: _github().create_issue(Path(review.repo_path), req.title, req.body))
        return made.model_dump(mode="json")

    @app.delete("/api/reviews/{review_id}")
    async def delete_review(review_id: str) -> dict:
        reviews().delete(review_id)
        return {"ok": True}

    @app.post("/api/reviews/{review_id}/stop")
    async def stop_review(review_id: str) -> dict:
        reviews().stop(review_id)
        return {"ok": True}

    @app.post("/api/reviews/{review_id}/findings/{finding_id}/fix")
    async def propose_fix(review_id: str, finding_id: str) -> dict:
        try:
            return reviews().propose_fix(review_id, finding_id).model_dump(mode="json")
        except SourceError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/reviews/{review_id}/findings/{finding_id}/fix/decision")
    async def decide_fix(review_id: str, finding_id: str, req: FixDecision) -> dict:
        try:
            return reviews().decide_fix(review_id, finding_id, req.approve).model_dump(mode="json")
        except SourceError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/reviews/{review_id}/findings/{finding_id}/fix/undo")
    async def undo_fix(review_id: str, finding_id: str) -> dict:
        try:
            return reviews().undo_fix(review_id, finding_id).model_dump(mode="json")
        except SourceError as exc:
            raise HTTPException(409, str(exc)) from exc

    # -- events ---------------------------------------------------------------------

    @app.websocket("/api/events")
    async def events(ws: WebSocket) -> None:
        origin_ok = ws.headers.get("origin") in allowed_origins
        host_ok = ws.headers.get("host") in allowed_hosts
        token_ok = secrets.compare_digest(ws.query_params.get("token", ""), ctx.token)
        if not (origin_ok and host_ok and token_ok):
            await ws.close(code=4403)
            return
        await ws.accept()
        try:
            async for event in ctx.bus.subscribe():
                await ws.send_json(event)
        except (WebSocketDisconnect, RuntimeError):
            pass

    # -- the interface itself ------------------------------------------------------

    if (ctx.static_dir / "index.html").exists():

        @app.get("/")
        @app.get("/index.html")
        def page() -> HTMLResponse:
            """The page, carrying the saved appearance so it applies before the first paint
            (an inline script would break the content policy; a meta tag does not)."""
            look = html.escape(load_settings(ctx.settings_path).appearance.model_dump_json(), quote=True)
            text = (ctx.static_dir / "index.html").read_text()
            text = text.replace("<head>", f'<head>\n    <meta name="meitapo-appearance" content="{look}" />', 1)
            return HTMLResponse(text, headers={"Cache-Control": "no-store"})

        app.mount("/", StaticFiles(directory=ctx.static_dir, html=True), name="ui")
    else:

        @app.get("/")
        def no_ui() -> Response:
            return Response("The interface is not built. Run: npm --prefix frontend run build", media_type="text/plain")

    return app
