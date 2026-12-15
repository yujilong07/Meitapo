"""User settings that persist between launches (data_dir/settings.json)."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from meitapo.agent.hooks import Hook
from meitapo.agent.mcp import McpServer
from meitapo.agent.permissions import CommandRule
from meitapo.agent.workspace import Workspace
from meitapo.paths import data_dir
from meitapo.planner import SHARES, SpeedPreference


class ModelRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    quant: str


_OLD_ACCENTS = {"acid": "blue", "cyan": "teal", "magenta": "pink", "amber": "blue", "white": "graphite"}


class Appearance(BaseModel):
    """How the interface looks. Kept here, not in the window: the window runs in private
    mode on a new port each launch, so it keeps nothing itself. The page is served with it
    (server.py), so it applies before the first paint."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    theme: Literal["system", "dark", "light"] = "system"
    accent: Literal["blue", "teal", "purple", "pink", "graphite"] = "blue"
    density: Literal["normal", "compact"] = "normal"
    size: int = Field(default=13, ge=12, le=16)  # the interface text size in px; all scales with it
    language: Literal["system", "uk", "en"] = "system"
    reduce_motion: bool = False  # no animations; the system's own setting does the same
    # The timeline of a task: each action with its output, file text or diff ("full"), or
    # one row each, opened by a click ("brief"). A request for approval always shows all.
    detail: Literal["full", "brief"] = "full"
    # The widths of the sidebar and of the task list, in px: the user drags the edges between
    # the panes. A value out of range falls back to the default, as any other part of the look.
    sidebar_width: int = Field(default=236, ge=180, le=320)
    list_width: int = Field(default=336, ge=260, le=560)

    @field_validator("accent", mode="before")
    @classmethod
    def _renamed_accent(cls, value: object) -> object:
        """The accents of the first look (decision 19), as the nearest of the current ones."""
        return _OLD_ACCENTS.get(value, value) if isinstance(value, str) else value


class Notifications(BaseModel):
    """How the window tells the user that a task ended or waits for them (decision 71):
    always a popup in the window, and the system's own when the window is not in front."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sound: bool = True  # a short tune with the popup
    tune: Literal["chiptune", "music_box", "bell"] = "chiptune"  # which (lib/alerts.svelte.ts)


class JiraSettings(BaseModel):
    """Jira Cloud for issues (app/jira.py, decision 95). The token is a secret: the interface is sent only
    whether one is set (`view`)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    site: str = ""  # https://<name>.atlassian.net
    email: str = ""  # the account the token belongs to
    token: str = ""  # an API token from the Atlassian account settings
    project: str = ""  # the project key a new issue goes to unless the sheet names another

    def view(self) -> dict:
        return {"site": self.site, "email": self.email, "project": self.project, "token_set": bool(self.token)}


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")  # tolerate settings from newer versions

    main_model: ModelRef | None = None  # the user's choice; None = follow the plan
    speed: SpeedPreference = SpeedPreference.BALANCED
    share: int = 100  # percent of the machine models may use (planner.SHARES); applies on restart
    thinking: bool = False  # let reasoning models think before answering (slower)
    workspaces: tuple[Workspace, ...] = ()  # folders shared with the model
    command_rules: tuple[CommandRule, ...] = ()  # commands run without asking, or never (agent/permissions.py)
    mcp_servers: tuple[McpServer, ...] = ()  # MCP servers the user added (agent/mcp.py)
    hooks: tuple[Hook, ...] = ()  # the user's checks at points of the model's work (agent/hooks.py)
    search_key: str = ""  # a Brave Search API key; empty: search without an account
    jira: JiraSettings = JiraSettings()  # Jira Cloud, for issues the user approves (app/jira.py)
    instructions: str = ""  # the user's own instructions to the model, in every chat (agent/instructions.py)
    appearance: Appearance = Appearance()
    notifications: Notifications = Notifications()

    @field_validator("notifications", mode="before")
    @classmethod
    def _notifications_or_default(cls, value: object) -> object:
        """Each part read on its own: one this version cannot read (an edit by hand, a tune
        of a newer version) is its default alone, never an error that resets every setting
        (load_settings falls back to the defaults on any error)."""
        if isinstance(value, Notifications):
            return value
        if not isinstance(value, dict):
            return Notifications()
        kept = {}
        for name, item in value.items():
            try:
                Notifications.model_validate({name: item})
            except ValidationError:
                continue
            kept[name] = item
        return Notifications.model_validate(kept)

    @field_validator("command_rules", mode="before")
    @classmethod
    def _rules_one_by_one(cls, value: object) -> object:
        """Each rule read on its own: one this version cannot read must not reset all the
        settings (load_settings falls back to the defaults on any error, and the next save
        would keep them). An effect it does not know is kept as "deny": a rule that cannot
        be understood never allows; a rule with no pattern is dropped."""
        if not isinstance(value, (list, tuple)):
            return ()
        kept = []
        for item in value:
            try:
                kept.append(CommandRule.model_validate(item))
            except ValidationError:
                if isinstance(item, dict) and isinstance(item.get("pattern"), str):
                    folder = item.get("folder")
                    kept.append(CommandRule(pattern=item["pattern"], effect="deny", folder=folder if isinstance(folder, str) else ""))
        return kept

    @field_validator("hooks", mode="before")
    @classmethod
    def _hooks_one_by_one(cls, value: object) -> object:
        """Each hook read on its own: one this version cannot read is dropped (a hook it does
        not understand never runs), and never resets the other settings."""
        if not isinstance(value, (list, tuple)):
            return ()
        kept = []
        for item in value:
            try:
                kept.append(Hook.model_validate(item))
            except ValidationError:
                continue
        return kept

    @field_validator("share", mode="before")
    @classmethod
    def _a_known_share(cls, value: object) -> object:
        """A share this version does not offer (an edit by hand, a newer version) is all of
        the machine, never an error that resets every setting."""
        return value if isinstance(value, int) and not isinstance(value, bool) and value in SHARES else 100

    @field_validator("appearance", mode="before")
    @classmethod
    def _look_field_by_field(cls, value: object) -> object:
        """Each part of the look read on its own: one this version cannot read (a value from a
        newer version, an edit by hand) falls back to its default alone, and never resets all
        the settings (load_settings falls back to the defaults on any error)."""
        if isinstance(value, Appearance):
            return value
        if not isinstance(value, dict):
            return {}
        kept = {}
        for name, item in value.items():
            try:
                Appearance.model_validate({name: item})
            except ValidationError:
                continue
            kept[name] = item
        return kept

    @field_validator("mcp_servers", mode="before")
    @classmethod
    def _servers_one_by_one(cls, value: object) -> object:
        """Each server read on its own, as the rules: one this version cannot read is left
        out, never all the settings."""
        if not isinstance(value, (list, tuple)):
            return ()
        kept = []
        for item in value:
            try:
                kept.append(McpServer.model_validate(item))
            except ValidationError:
                continue
        return kept

    def view(self) -> dict:
        """What the interface is sent: everything but the secrets (the search key: only
        whether one is set; an MCP server's environment: only its names)."""
        data = self.model_dump(mode="json", exclude={"search_key", "mcp_servers", "jira"})
        data["search_key_set"] = bool(self.search_key)
        data["mcp_servers"] = [server.view() for server in self.mcp_servers]
        data["jira"] = self.jira.view()
        return data


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings(path: Path | None = None) -> Settings:
    path = path or settings_path()
    try:
        return Settings.model_validate_json(path.read_text())
    except (OSError, ValueError):
        return Settings()


# Settings are changed from the server's loop, its worker threads and the runtime's thread:
# a load, a change and a save in two of them at once lost one of the changes (a folder
# trusted "always" while the runtime saved the model it downloaded).
_LOCK = threading.RLock()


def save_settings(settings: Settings, path: Path | None = None) -> None:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with _LOCK:
        # Created readable by the user only: it may hold an API key (a chmod after the
        # write left it readable by others for a moment).
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(settings.model_dump_json(indent=2))
        os.chmod(tmp, 0o600)  # a tmp file left by an older version keeps its mode on open
        tmp.replace(path)


def update_settings(change: Callable[[Settings], Settings], path: Path | None = None) -> Settings:
    """Load, change and save the settings as one step; returns what was saved."""
    with _LOCK:
        settings = change(load_settings(path))
        save_settings(settings, path)
        return settings
