"""What the API's routes share: the services they call, and how a refusal is answered."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from fastapi import HTTPException

from meitapo.agent.mcp import McpHub
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.explainer import Explainer
from meitapo.app.github import GithubService
from meitapo.app.jira import JiraService
from meitapo.app.market import ModelMarket
from meitapo.app.notifier import Kind
from meitapo.app.preview import PreviewService
from meitapo.app.projects import ProjectError
from meitapo.app.pulls import PullWatcher
from meitapo.app.runtime import ModelRuntime
from meitapo.errors import Refusal
from meitapo.review.service import ReviewService
from meitapo.running import Watcher

T = TypeVar("T")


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
    explainer: Explainer | None = None  # commits explained by the model (app/explainer.py)
    running: Watcher | None = None  # what runs for a project: programs, containers (running.py, decision 118)
    # The system's notification (title, body, key, kind, sound -> shown); None where it is not wanted (tests).
    notify: Callable[[str, str, str, Kind, bool], bool] | None = None
    # Shows a project's folder in the file manager (app/folders.py); None where there is no desktop (tests).
    open_folder: Callable[[Path], None] | None = None


def refuse(status: int, message: str, code: str, /, **params: object) -> HTTPException:
    """An HTTP error whose cause is a Refusal: answered with its code (see `refused` in server.py)."""
    error = HTTPException(status, message)
    error.__cause__ = Refusal(message, code, **params)
    return error


def project_refusal(exc: ProjectError) -> HTTPException:
    """A project's refusal as an HTTP error: a missing project is 404, anything else 409."""
    return refuse(404 if exc.code == "project.missing" else 409, str(exc), exc.code, **exc.params)


def review_service(ctx: AppContext) -> ReviewService:
    if ctx.reviews is None:
        raise refuse(404, "code review is not available", "review.unavailable")
    return ctx.reviews
