"""The app's state, its settings, the folders, command rules, hooks and MCP servers the user sets."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict, Field

from meitapo import __version__
from meitapo.agent import hooks as userhooks
from meitapo.agent import permissions
from meitapo.agent.instructions import USER_LENGTH
from meitapo.agent.mcp import McpServer, split_command
from meitapo.agent.mcp import name_error as mcp_name_error
from meitapo.agent.permissions import CommandRule
from meitapo.agent.workspace import Workspace
from meitapo.app.notifier import Kind
from meitapo.app.routes.common import AppContext, refuse
from meitapo.errors import Refusal
from meitapo.jira import api as jira_api
from meitapo.planner import SpeedPreference
from meitapo.settings import Appearance, Notifications, Settings, load_settings, update_settings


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


def _check_jira_patch(patch: JiraPatch) -> None:
    """A site or a project key that cannot be used is refused when it is saved, not at the first issue."""
    try:
        if patch.site:
            jira_api.check_site(patch.site)
        if patch.project:
            jira_api.check_project(patch.project)
    except Refusal as exc:
        raise refuse(422, str(exc), exc.code, **exc.params) from exc


def router(ctx: AppContext) -> APIRouter:
    api = APIRouter()

    @api.get("/api/state")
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

    @api.patch("/api/settings")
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

    @api.post("/api/notify")
    def notify(req: NotifyRequest) -> dict:
        """The system's notification, asked by the window while it is not in front: a
        task ended or waits for the user (decision 71). A plain `def`: the system call
        runs in a worker thread."""
        if ctx.notify is None:
            return {"shown": False}
        return {"shown": ctx.notify(req.title, req.body, req.key, req.kind, req.sound)}

    @api.post("/api/pick-folder")
    def pick_folder(req: PickRequest) -> dict:
        """The window's own folder dialog; waits until the user chooses or cancels (a
        plain `def`: it runs in a worker thread, the server goes on meanwhile)."""
        if ctx.pick_folder is None:
            raise refuse(404, "no window to show a folder dialog in", "folder.no_dialog")
        return {"path": ctx.pick_folder(req.start)}

    @api.put("/api/workspaces")
    def set_workspaces(req: WorkspacesRequest) -> dict:
        checked = []
        for ws in req.workspaces:
            path = Path(ws.path).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise refuse(400, f"not a folder: {ws.path}", "folder.not_folder", path=ws.path)
            if path.resolve() == Path.home().resolve() or path.resolve() == Path("/"):
                raise refuse(400, "share a specific folder, not the whole home folder or disk", "folder.too_wide")
            checked.append(Workspace(path=str(path.resolve()), access=ws.access))
        settings = update_settings(
            lambda current: current.model_copy(update={"workspaces": tuple(checked)}), ctx.settings_path
        )
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    # The user's rules for commands (agent/permissions.py), one at a time: each change is
    # made on the rules as saved, so a rule kept from a command card meanwhile is never
    # lost to a list the settings page sent before it saw it.
    @api.post("/api/command-rules")
    def add_command_rule(rule: CommandRuleRequest) -> dict:
        """Add a rule, or change the effect of the one with the same pattern and folder."""
        problem = permissions.pattern_error(rule.pattern)
        if problem is not None:
            raise refuse(400, f"not a rule: {rule.pattern} ({problem})", "rule.bad_pattern", pattern=rule.pattern)
        folder = rule.folder
        # A folder already kept stays as it is, there or not (a project removed since).
        if folder and folder not in {kept.folder for kept in load_settings(ctx.settings_path).command_rules}:
            path = Path(folder).expanduser()
            if not path.is_absolute() or not path.is_dir():
                raise refuse(400, f"not a folder: {folder}", "folder.not_folder", path=folder)
            folder = str(path.resolve())
        new = CommandRule(pattern=rule.pattern.strip(), effect=rule.effect, folder=folder)
        settings = update_settings(
            lambda current: current.model_copy(update={"command_rules": permissions.with_rules(current.command_rules, [new])}),
            ctx.settings_path,
        )
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    @api.post("/api/command-rules/remove")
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
    @api.post("/api/hooks")
    def add_hook(req: HookRequest) -> dict:
        folder = Path(req.folder).expanduser()
        if not folder.is_absolute() or not folder.is_dir():
            raise refuse(400, f"not a folder: {req.folder}", "folder.not_folder", path=req.folder)
        hook = userhooks.Hook(
            event=req.event, command=req.command.strip(), folder=str(folder.resolve()), match=req.match.strip()
        )
        problem = userhooks.hook_error(hook)
        if problem is not None:
            raise refuse(400, f"not a hook: {problem}", f"hook.{problem}")
        settings = update_settings(
            lambda current: current.model_copy(update={"hooks": userhooks.with_hook(current.hooks, hook)}),
            ctx.settings_path,
        )
        ctx.bus.publish("settings", settings=settings.view())
        return settings.view()

    @api.post("/api/hooks/remove")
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
                raise refuse(404, f"no MCP server {name}", "mcp.missing", name=name)
            servers = [change(server) if server.name == name else server for server in current.mcp_servers]
            return current.model_copy(update={"mcp_servers": tuple(s for s in servers if s is not None)})

        return _servers_changed(update_settings(apply, ctx.settings_path))

    @api.post("/api/mcp-servers")
    def add_mcp_server(req: McpServerRequest) -> dict:
        name = req.name.strip()
        if mcp_name_error(name):
            raise refuse(400, f"not a server name: {name}", "mcp.bad_name", name=name)
        try:
            command = tuple(split_command(req.command))
        except ValueError as exc:  # no `from exc`: the Refusal is the cause the window reads
            raise refuse(400, f"the command cannot be read: {exc}", "mcp.no_command")  # noqa: B904
        if not command:
            raise refuse(400, "no command", "mcp.no_command")
        env: dict[str, str] = {}
        for line in req.env.splitlines():
            if not line.strip():
                continue
            key, equals, value = line.strip().partition("=")
            if not equals or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key.strip()):
                raise refuse(400, f"not KEY=VALUE: {key}", "mcp.bad_env", line=key.strip()[:40])
            env[key.strip()] = value
        server = McpServer(name=name, command=command, env=env)

        def apply(current: Settings) -> Settings:
            if any(s.name == name for s in current.mcp_servers):
                raise refuse(409, f"an MCP server is already named {name}", "mcp.exists", name=name)
            return current.model_copy(update={"mcp_servers": (*current.mcp_servers, server)})

        return _servers_changed(update_settings(apply, ctx.settings_path))

    @api.post("/api/mcp-servers/remove")
    def remove_mcp_server(req: McpNameRequest) -> dict:
        return _change_server(req.name, lambda server: None)

    @api.post("/api/mcp-servers/enable")
    def enable_mcp_server(req: McpNameRequest) -> dict:
        return _change_server(req.name, lambda server: server.model_copy(update={"enabled": bool(req.enabled)}))

    @api.post("/api/mcp-servers/forget")
    def forget_mcp_tool(req: McpNameRequest) -> dict:
        """A tool allowed "always" is asked about again."""
        return _change_server(
            req.name, lambda server: server.model_copy(update={"allowed": tuple(t for t in server.allowed if t != req.tool)})
        )

    @api.post("/api/mcp-servers/restart")
    def restart_mcp_server(req: McpNameRequest) -> dict:
        if ctx.mcp is not None:
            ctx.mcp.restart(req.name)
        return {"mcp": ctx.mcp.status() if ctx.mcp else []}

    return api
