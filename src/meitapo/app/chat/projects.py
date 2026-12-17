"""ChatService: projects, features, previews, issues and pull requests (taken back into the class by name)."""

from __future__ import annotations

import asyncio
import builtins
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from meitapo.agent import (
    instructions,
    issue_draft,
    launch,
    sandbox,
    skills,
    split as feature_split,
    structured,
    supervisor,
)
from meitapo.agent.changes import ChangeError
from meitapo.agent.workspace import PathError, Policy
from meitapo.app import project_files, projects as _projects
from meitapo.app.chat.models import Chat, ChatError, PreviewTarget
from meitapo.app.projects import ProjectError
from meitapo.app.tasks import Task
from meitapo.github import pull as pull_git

if TYPE_CHECKING:
    from meitapo.app.chat.service import ChatService


# -- projects (app/projects.py) -------------------------------------------

def project_views(self: ChatService) -> builtins.list[dict]:
    out = []
    for project in self.projects.projects:
        folder = Path(project.path)
        rules = instructions.find(folder, self._policy()) if self._policy else None
        out.append(project.model_dump(mode="json") | {
            "folder": self._shown(folder), "exists": folder.is_dir(), "git": (folder / ".git").exists(),
            "instructions": rules.name if rules else "",  # the file the model is told, if any
        })  # fmt: skip
    return out


def _publish_projects(self: ChatService) -> None:
    self.bus.publish("projects", projects=self.project_views())


def new_project(self: ChatService, folder: str, name: str = "") -> _projects.Project:
    """A project for a folder the model may use (never secrets or Meitapo's own data;
        not the whole home folder or disk). The folder may not exist yet: a new project
        is built into it."""
    if not folder.strip():
        raise ProjectError("name the project's folder", "project.no_folder")
    try:
        real = self._policy().locate(folder) if self._policy else Path(folder).expanduser().resolve()
    except PathError as exc:
        raise ProjectError(str(exc), "project.unreachable", folder=folder) from None
    home = (self._policy().home if self._policy else Path.home()).resolve()
    if real in (home, Path(real.anchor)):
        raise ProjectError("a project is one folder, not the whole home folder or disk", "project.too_wide")
    if real.exists() and not real.is_dir():
        raise ProjectError(f"{folder} is a file, not a folder", "project.is_file", folder=folder)
    project = self.projects.add(name, real)
    self._publish_projects()
    return project


def rename_project(self: ChatService, project_id: str, name: str) -> None:
    self.projects.rename(project_id, name)
    self._publish_projects()


def delete_project(self: ChatService, project_id: str) -> None:
    """Forget the project, its features and its chats; its folder stays as it is."""
    self.projects.remove(project_id)
    for chat in [c for c in self._chats.values() if c.project == project_id]:
        self.delete(chat.id)
    self._publish_projects()


def _project_policy(self: ChatService, project_id: str) -> tuple[Path, Policy]:
    """The project's folder and the policy its files are read and written with."""
    project = self.projects.get(project_id)  # ProjectError when it is gone
    if self._policy is None:
        raise ProjectError("the project's folder is not reachable", "project.unreachable")
    return Path(project.path), self._policy()


def project_folder(self: ChatService, project_id: str) -> Path:
    folder, policy = self._project_policy(project_id)
    return project_files.root_of(folder, policy)


def project_memory(self: ChatService, project_id: str) -> project_files.Memory:
    folder, policy = self._project_policy(project_id)
    return project_files.read_memory(folder, policy)


def save_project_memory(self: ChatService, project_id: str, text: str) -> project_files.Memory:
    """The user's own edit of the project's memory: it is their approval, so no diff."""
    folder, policy = self._project_policy(project_id)
    return project_files.write_memory(folder, policy, text)


def project_skills(self: ChatService, project_id: str) -> builtins.list[skills.Skill]:
    folder, policy = self._project_policy(project_id)
    return project_files.list_skills(folder, policy)


def preview_target(self: ChatService, project_id: str) -> PreviewTarget:
    """The project's folder and the sandbox a start command of its preview would run in, the same one as
        the model's commands (the project's folder writable, secrets hidden). Called off the event loop: the
        first probe starts bubblewrap."""
    project = self.projects.get(project_id)
    folder, policy = self._project_policy(project_id)
    root = project_files.root_of(folder, policy)
    found = self._sandbox_result()
    return PreviewTarget(
        title=project.name,
        folder=root,
        shown=policy.show(root),
        confinement=sandbox.confine(found, policy, root),
        sandbox_code="" if found.note is None else found.note.code,
        worked=project.start,
    )


async def guess_start(self: ChatService, project_id: str, *, asked: bool = False) -> str:
    """The start command the model reads out of the project's files (agent/launch.py), or "" when it
        finds none. Only for a project that declares none; nothing is run here.

        The sheet asks by itself when it opens: then an answer about the same files is given again, and
        while a task runs the model is left to it (it has one slot: another question in it costs the task
        its prompt cache). `asked`: the user pressed for it, so the model is asked anew."""
    folder = self.project_folder(project_id)
    base_url = self._base_url()
    if base_url is None:
        raise ChatError("the model is not ready yet", "model.not_ready")
    limit = max(3000, min(12_000, supervisor.budget(self._context()) // 2))
    told = await asyncio.to_thread(launch.facts, folder, limit)
    kept = self._guesses.get(project_id)
    if not asked and kept is not None and kept[0] == told:
        return kept[1]
    flying = self._guessing.get(project_id)
    if flying is None or flying.done():
        if not asked and self._running is not None:
            raise ChatError("a task is running: the model is not asked on its own", "preview.guess_busy")
        flying = self._guessing[project_id] = asyncio.create_task(self._ask_start(project_id, base_url, told))
    return await asyncio.shield(flying)  # a sheet closed while the model answers: the answer is still kept


async def _ask_start(self: ChatService, project_id: str, base_url: str, told: str) -> str:
    async with self._client_factory() as client:
        try:
            command = await launch.guess(client, base_url, told)
        except (structured.StructuredError, httpx.HTTPError) as exc:
            raise ChatError(f"the model could not say how the project starts: {exc}", "preview.guess_failed", detail=exc) from exc
    self._guesses[project_id] = (told, command)
    return command


def _on_previews(self: ChatService, event: dict) -> None:
    """A command that served in a preview is remembered for its project; a remembered one that
        fails is forgotten. Each state of a preview counts once: the list keeps old previews."""
    for view in reversed(event.get("previews", [])):  # oldest first: the newest has the last word
        key = (view["id"], view["state"])
        if view["kind"] != "command" or view["state"] not in ("running", "failed") or key in self._previewed:
            continue
        self._previewed.add(key)
        if view["state"] == "running":
            self.projects.set_start(view["project_id"], view["command"])
        elif any(p.id == view["project_id"] and p.start == view["command"] for p in self.projects.projects):
            self.projects.set_start(view["project_id"], "")


def new_feature(self: ChatService, project_id: str, title: str, details: str = "") -> _projects.Feature:
    """A feature and its chat, named after it. Nothing runs until it is started."""
    chat = Chat(project=project_id)
    feature = self.projects.add_feature(project_id, title, details, chat.id)
    chat.feature, chat.title = feature.id, feature.title
    self._register(chat)
    self._publish_projects()
    return feature


async def split_project(self: ChatService, project_id: str, request: str) -> tuple[_projects.Feature, ...]:
    """A big request split into features (agent/split.py), each with its own chat and none
        started: the user starts them one by one, each with a fresh context. Refuses a request
        that is too long (it is not cut) and a split the model could not make."""
    self.projects.get(project_id)  # refuses an unknown project
    text = request.strip()
    if not text:
        raise _projects.ProjectError("the request to split is empty")
    if len(text) > feature_split.REQUEST_LENGTH:
        raise _projects.ProjectError(
            f"the request is longer than {feature_split.REQUEST_LENGTH} characters: split it in parts"
        )
    base_url = self._base_url()
    if base_url is None:
        raise _projects.ProjectError("the model is not running: start it, then split the request")
    async with self._client_factory() as client:
        try:
            drafts = await feature_split.derive(client, base_url, text)
        except (structured.StructuredError, httpx.HTTPError) as exc:
            raise _projects.ProjectError(f"the request could not be split: {exc}") from exc
    return tuple(self.new_feature(project_id, draft.title, draft.details) for draft in drafts)


async def draft_issue(self: ChatService, task_id: str) -> tuple[str, issue_draft.Draft]:
    """A GitHub issue drafted from a task of a project (agent/issue_draft.py), with the
        project's id. Nothing is created here: the user edits the draft and approves it
        (app/github.py). Refuses a task outside a project and a model that is not running."""
    task = self.tasks.get(task_id)
    if task is None:
        raise ChatError(f"no task {task_id}", "task.missing")
    project = self._project_of(self.get(task.chat_id))
    if project is None:
        raise ChatError("the task is not in a project: only a project's task becomes an issue", "github.no_project")
    return project[0].id, await self._draft_issue(project[0].id, task.request)


async def draft_feature_issue(self: ChatService, feature_id: str) -> tuple[str, issue_draft.Draft]:
    """A GitHub issue drafted from a feature: its title and description, as the feature starts."""
    project, feature = self.projects.find_feature(feature_id)  # ProjectError when it is gone
    request = f"{feature.title}\n\n{feature.details}" if feature.details else feature.title
    return project.id, await self._draft_issue(project.id, request)


def pull_source_task(self: ChatService, task_id: str) -> tuple[str, str, builtins.list[Path]]:
    """What a pull request is drafted from for a task of a project: the project's id, the request, and
        the files the task's chat changed (applied changes, not undone)."""
    task = self.tasks.get(task_id)
    if task is None:
        raise ChatError(f"no task {task_id}", "task.missing")
    chat = self.get(task.chat_id)
    project = self._project_of(chat)
    if project is None:
        raise ChatError("the task is not in a project: only a project's task becomes a pull request", "github.no_project")
    return project[0].id, task.request, self._changed_paths(chat)


def pull_source_feature(self: ChatService, feature_id: str) -> tuple[str, str, builtins.list[Path]]:
    """The same for a feature: its title and description, and the files its chat changed."""
    project, feature = self.projects.find_feature(feature_id)  # ProjectError when it is gone
    request = f"{feature.title}\n\n{feature.details}" if feature.details else feature.title
    chat = self._chats.get(feature.chat_id)
    return project.id, request, self._changed_paths(chat) if chat is not None else []


def _changed_paths(self: ChatService, chat: Chat) -> builtins.list[Path]:
    """The files the chat's changes wrote and still stand (not undone), in the order written."""
    found: builtins.list[Path] = []
    for message in chat.messages:
        for call in message.tool_calls:
            if call.change is None or call.change.status != "applied":
                continue
            try:
                path = Path(self.changes.get(call.change.id).path)
            except ChangeError:
                continue  # the record is gone
            if path not in found:
                found.append(path)
    return found


def pull_diff_limit(self: ChatService) -> int:
    """Characters of the diff the model may read to describe a change: what the review's prompt may
        take, halved, and never more than the app reads (the model's context size sets it)."""
    return min(pull_git.DIFF_LENGTH, supervisor.budget(self._context()) // 2)


async def draft_pull(self: ChatService, request: str, files: builtins.list[str], diff: str) -> issue_draft.Draft:
    """A pull request's title and description, written by the model from the work asked for, the
        files chosen and the diff. Nothing is created here (app/github.py)."""
    base_url = self._base_url()
    if base_url is None:
        raise ChatError("the model is not ready yet", "model.not_ready")
    async with self._client_factory() as client:
        try:
            return await issue_draft.derive_pull(
                client, base_url, issue_draft.pull_request(request, files, diff), home=str(Path.home())
            )
        except (structured.StructuredError, httpx.HTTPError) as exc:
            raise ChatError(f"the pull request could not be drafted: {exc}", "github.draft_failed", detail=exc) from exc


async def _draft_issue(self: ChatService, project_id: str, request: str) -> issue_draft.Draft:
    base_url = self._base_url()
    if base_url is None:
        raise ChatError("the model is not ready yet", "model.not_ready")
    async with self._client_factory() as client:
        try:
            return await issue_draft.derive(client, base_url, request, home=str(Path.home()))
        except (structured.StructuredError, httpx.HTTPError) as exc:
            raise ChatError(f"the issue could not be drafted: {exc}", "github.draft_failed", detail=exc) from exc


def update_feature(
    self: ChatService, feature_id: str, title: str | None = None, details: str | None = None, done: bool | None = None
) -> None:
    feature = self.projects.update_feature(feature_id, title, details, done)
    chat = self._chats.get(feature.chat_id)
    if chat is not None and chat.title != feature.title:
        chat.title = feature.title
        self._save(chat)
        self.bus.publish("chats", chats=self.list())
    self._publish_projects()


def delete_feature(self: ChatService, feature_id: str) -> None:
    _, feature = self.projects.find_feature(feature_id)
    if feature.chat_id in self._chats:
        self.delete(feature.chat_id)  # takes the feature with it
    else:
        self.projects.remove_feature(feature_id)
        self._publish_projects()


def start_feature(self: ChatService, feature_id: str, *, thinking: bool = False) -> Task:
    """Send the feature's description as the first request of its chat."""
    _, feature = self.projects.find_feature(feature_id)
    request = f"{feature.title}\n\n{feature.details}" if feature.details else feature.title
    return self.send(feature.chat_id, request, thinking=thinking)
