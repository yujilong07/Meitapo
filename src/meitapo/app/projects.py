"""Projects and their features: where the work of many chats belongs.

A project is a folder (often a git repository) the user works on. A feature is one piece
of work in it, with its own chat: the feature's requests, its tasks on the board, and
what the model did, stay together. A project also has chats of its own, for work on the
project as a whole. Later a project maps to a GitHub repository or a Jira project and a
feature to an issue.

The model is told which project (and feature) a chat is about, once, in the system
prompt: the same text at every request of that chat, so the prompt cache holds.
Files on disk are never touched here: removing a project removes Meitapo's record of
it and its chats, never the folder.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

from pydantic import BaseModel, Field

from meitapo.errors import Refusal

NAME_LENGTH = 80
TITLE_LENGTH = 120
DETAILS_LENGTH = 4000


def _now() -> float:
    return time.time()


def _id() -> str:
    return uuid.uuid4().hex[:12]


class ProjectError(Refusal, ValueError):
    """A request the store refuses (shown to the user as is)."""


class Feature(BaseModel):
    id: str = Field(default_factory=_id)
    title: str
    details: str = ""  # what it should do, in the user's words
    chat_id: str  # the feature's own chat
    done: bool = False  # the user said it is finished
    created: float = Field(default_factory=_now)


class Project(BaseModel):
    id: str = Field(default_factory=_id)
    name: str
    path: str  # the folder, absolute
    features: list[Feature] = []
    created: float = Field(default_factory=_now)
    start: str = ""  # the command that served the project (a task's passing trial run or a preview)

    def feature(self, feature_id: str) -> Feature | None:
        return next((f for f in self.features if f.id == feature_id), None)


class ProjectList(BaseModel):
    projects: list[Project] = []


class ProjectStore:
    """The projects, saved after every change."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.projects: list[Project] = []
        try:
            self.projects = ProjectList.model_validate_json(path.read_text()).projects
        except (OSError, ValueError):
            pass  # none yet, or a damaged file: it must not stop the app

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(ProjectList(projects=self.projects).model_dump_json())
        tmp.replace(self.path)

    def get(self, project_id: str) -> Project:
        project = next((p for p in self.projects if p.id == project_id), None)
        if project is None:
            raise ProjectError(f"no project {project_id}", "project.missing")
        return project

    def find_feature(self, feature_id: str) -> tuple[Project, Feature]:
        for project in self.projects:
            feature = project.feature(feature_id)
            if feature is not None:
                return project, feature
        raise ProjectError(f"no feature {feature_id}", "feature.missing")

    def add(self, name: str, folder: Path) -> Project:
        """`folder` is already checked by the caller (allowed, inside home, not home)."""
        if any(Path(p.path) == folder for p in self.projects):
            raise ProjectError(f"there is a project for {folder} already", "project.exists", folder=folder)
        name = _line(name, NAME_LENGTH) or folder.name
        project = Project(name=name, path=str(folder))
        self.projects.append(project)
        self.save()
        return project

    def rename(self, project_id: str, name: str) -> Project:
        project = self.get(project_id)
        project.name = _line(name, NAME_LENGTH) or project.name
        self.save()
        return project

    def set_start(self, project_id: str, command: str) -> None:
        """Remembers the command that served the project: the preview offers it again (decision 103)."""
        project = next((p for p in self.projects if p.id == project_id), None)
        if project is not None and project.start != command:
            project.start = command
            self.save()

    def remove(self, project_id: str) -> Project:
        project = self.get(project_id)
        self.projects.remove(project)
        self.save()
        return project

    def add_feature(self, project_id: str, title: str, details: str, chat_id: str) -> Feature:
        project = self.get(project_id)
        title = _line(title, TITLE_LENGTH)
        if not title:
            raise ProjectError("a feature needs a title", "feature.no_title")
        feature = Feature(title=title, details=details.strip()[:DETAILS_LENGTH], chat_id=chat_id)
        project.features.append(feature)
        self.save()
        return feature

    def update_feature(
        self, feature_id: str, title: str | None = None, details: str | None = None, done: bool | None = None
    ) -> Feature:
        _, feature = self.find_feature(feature_id)
        if title is not None and _line(title, TITLE_LENGTH):
            feature.title = _line(title, TITLE_LENGTH)
        if details is not None:
            feature.details = details.strip()[:DETAILS_LENGTH]
        if done is not None:
            feature.done = done
        self.save()
        return feature

    def remove_feature(self, feature_id: str) -> Feature:
        project, feature = self.find_feature(feature_id)
        project.features.remove(feature)
        self.save()
        return feature


def scope(project: Project, feature: Feature | None, shown: str) -> str:
    """What the model is told about the chat's project: where it is and, in a feature's
    chat, what the feature is. Facts only; `shown` is the folder as the model writes it."""
    text = (
        f"This chat is about the project {project.name!r} in {shown}: work in that folder "
        "(a path without ~ or / is taken in it)."
    )
    if feature is not None:
        text += f" The feature this chat is for: {feature.title}."
        if feature.details:
            text += f" What it should do: {feature.details}"
    return text


def _line(text: str, limit: int) -> str:
    return " ".join(text.split())[:limit]
