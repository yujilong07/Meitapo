"""ChatService: where a task may read and write, the user's decisions on it, and undo."""

from __future__ import annotations

import builtins
from pathlib import Path
from typing import TYPE_CHECKING

from meitapo.agent import contract as taskcontract, guided, instructions, skills
from meitapo.agent.changes import ChangeError
from meitapo.agent.workspace import PathError
from meitapo.app import projects as _projects
from meitapo.app.chat.models import Chat, ChatError, Decision, ToolCall
from meitapo.app.chat.support import _digest, _read_text
from meitapo.app.projects import ProjectError

if TYPE_CHECKING:
    from meitapo.app.chat.service import ChatService


def _project_of(self: ChatService, chat: Chat) -> tuple[_projects.Project, _projects.Feature | None] | None:
    if not chat.project:
        return None
    try:
        project = self.projects.get(chat.project)
    except ProjectError:
        return None  # the project was removed
    return project, project.feature(chat.feature) if chat.feature else None


def _shown(self: ChatService, path: Path) -> str:
    return self._policy().show(path) if self._policy else str(path)


def _scope(self: ChatService, chat: Chat) -> str:
    """What the model is told about the chat's project (fixed for the chat)."""
    found = self._project_of(chat)
    if found is None:
        return ""
    project, feature = found
    return _projects.scope(project, feature, self._shown(Path(project.path)))


def _read_rules(self: ChatService, chat: Chat) -> str:
    """The user's and the chat's project's instructions, as the model is told them."""
    user = self._user_instructions().strip()[: instructions.USER_LENGTH]
    found = self._project_of(chat)
    policy = self._policy_for(chat.id)
    project = None
    memory = listing = ""
    if found is not None and policy is not None:
        folder = Path(found[0].path)
        limit = instructions.budget(self._context())
        room = max(limit - len(user), limit // 2)
        # Memory takes at most a third of the room and the skill list a sixth; the project's
        # own instructions keep at least half, so the three together never pass the room.
        memory = instructions.memory(folder, policy, room // 3)
        listing = skills.section(folder, policy, room // 6)
        project = instructions.read(folder, policy, max(room - len(memory) - len(listing), room // 2))
        if project is not None and project.kept == project.lines:  # the model is shown it whole
            self._seen.setdefault(chat.id, {})[project.path] = _digest(_read_text(project.path) or "")
    return "\n\n".join(part for part in (instructions.section(user, project), memory, listing) if part)


def _placed(self: ChatService, chat: Chat, request: str) -> str:
    """The request as the app reads it: in a project's chat, a request that names no
        path is about the project's folder, so the app opens it first, checks it after a
        change and builds into it, as if the user had named it."""
    found = self._project_of(chat)
    if found is None or any(self._names_a_place(chat, named) for named in guided.named_paths(request)):
        return request
    return f"{request}\n(In {self._shown(Path(found[0].path))}.)"


def _names_a_place(self: ChatService, chat: Chat, named: str) -> bool:
    """A path the user means: one in the home folder (~/...), or one that exists. Not
        an address in a specification (`/bookings`, `/api/v1`), which looks like a path."""
    if named.startswith("~"):
        return True
    policy = self._policy_for(chat.id)
    try:
        return policy is not None and policy.locate(named).exists()
    except (PathError, OSError):
        return False


def decide(self: ChatService, chat_id: str, call_id: str, decision: Decision) -> None:
    """The user's answer to a request: folder access, a file change, a command."""
    future = self._approvals.get(call_id)
    if future is None or future.done():
        raise ChatError("this is not waiting for a decision", "decision.not_waiting")
    future.set_result(decision)


def edit_contract(self: ChatService, chat_id: str, call_id: str, changes: bool, items: builtins.list[str]) -> None:
    """The user's version of the running task's contract (agent/contract.py): the review
        judges it, and the model is told before its next step."""
    chat = self.get(chat_id)
    running = self._running
    if running is None or running.chat_id != chat_id:
        raise ChatError("the task is not running", "contract.not_running")
    call = self._contract_call(chat, call_id)
    if call is None:
        raise ChatError("no contract of the running task", "contract.missing")
    terms = taskcontract.edited(changes, items)
    if terms is None:
        raise ChatError("a contract needs one to six conditions", "contract.invalid")
    call.detail = {**terms.detail(), "edited": "yes"}
    self._contracts[chat_id] = terms
    self._contract_edits[chat_id] = terms
    self._save(chat)
    message = next(m for m in chat.messages if call in m.tool_calls)
    self._publish_message(chat, message)


def _contract_call(chat: Chat, call_id: str) -> ToolCall | None:
    """The current task's contract step with this id."""
    for message in reversed(chat.messages):
        if message.role == "user":
            return None
        for call in message.tool_calls:
            if call.id == call_id and call.name == taskcontract.TOOL and call.status == "done":
                return call
    return None


def undo(self: ChatService, chat_id: str, change_id: str) -> None:
    chat = self.get(chat_id)
    try:
        change = self.changes.undo(change_id)
    except ChangeError as exc:
        raise ChatError(str(exc)) from exc
    for message in chat.messages:
        for call in message.tool_calls:
            if call.change and call.change.id == change_id:
                call.change = call.change.model_copy(update={"status": change.status})
                self._save(chat)
                self._publish_message(chat, message)
