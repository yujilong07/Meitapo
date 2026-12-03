"""User settings that persist between launches (data_dir/settings.json)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from meitapo.agent.workspace import Workspace
from meitapo.paths import data_dir
from meitapo.planner import SpeedPreference


class ModelRef(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    quant: str


class Appearance(BaseModel):
    """How the interface looks. Kept here, not in the window: the window runs in private
    mode on a new port each launch, so it keeps nothing itself. The page is served with it
    (server.py), so it applies before the first paint."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    theme: Literal["system", "dark", "light"] = "system"
    accent: Literal["acid", "cyan", "magenta", "amber", "white"] = "acid"
    density: Literal["normal", "compact"] = "normal"
    size: int = Field(default=13, ge=12, le=15)  # the interface text size in px; all scales with it
    language: Literal["system", "uk", "en"] = "system"


class Settings(BaseModel):
    model_config = ConfigDict(extra="ignore")  # tolerate settings from newer versions

    main_model: ModelRef | None = None  # the user's choice; None = follow the plan
    speed: SpeedPreference = SpeedPreference.BALANCED
    thinking: bool = False  # let reasoning models think before answering (slower)
    workspaces: tuple[Workspace, ...] = ()  # folders shared with the model
    search_key: str = ""  # a Brave Search API key; empty: search without an account
    instructions: str = ""  # the user's own instructions to the model, in every chat (agent/instructions.py)
    appearance: Appearance = Appearance()

    def view(self) -> dict:
        """What the interface is sent: everything but the key (only whether one is set)."""
        data = self.model_dump(mode="json", exclude={"search_key"})
        data["search_key_set"] = bool(self.search_key)
        return data


def settings_path() -> Path:
    return data_dir() / "settings.json"


def load_settings(path: Path | None = None) -> Settings:
    path = path or settings_path()
    try:
        return Settings.model_validate_json(path.read_text())
    except (OSError, ValueError):
        return Settings()


def save_settings(settings: Settings, path: Path | None = None) -> None:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(settings.model_dump_json(indent=2))
    os.chmod(tmp, 0o600)  # it may hold an API key: readable by the user only
    tmp.replace(path)
