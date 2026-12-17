"""ChatService: what the loop does around the steps of a turn: look, outline, contract, repair, handoff."""

from __future__ import annotations

import builtins
import json
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from meitapo import running
from meitapo.agent import (
    codecheck,
    contract as taskcontract,
    facts,
    guided,
    hooks as userhooks,
    plan as taskplan,
    structured,
)
from meitapo.agent.changes import Change, ChangeError
from meitapo.agent.tools import CONTROL_TOOLS, Toolbox
from meitapo.agent.workspace import PathError, Policy
from meitapo.app import project_files
from meitapo.app.chat.models import Chat, CheckResult, Message, ToolCall, _id
from meitapo.app.chat.notes import (
    HANDOFF,
    HANDOFF_REASONS,
    HANDOFF_SERVER,
    HANDOFF_SERVICES,
    KEEP_WHOLE,
    MAX_LOOKS,
    OUTLINE_CHARS,
    PLAN_ALL_DONE,
    PLAN_CARRIED,
    PLAN_IDLE,
    PLAN_NEXT,
    SHORTEN_ALWAYS,
    SHORTEN_AT,
    SHORTEN_GAIN,
    STUCK,
    STUCK_FAILURE,
    STUCK_REASONS,
    STUCK_REVIEW,
    NOT_SHOWN,
    NOT_SHOWN_HOW,
    UNREACHED,
    UNREAD,
)
from meitapo.app.chat.shaping import _Earlier
from meitapo.app.chat.support import (
    _call_path,
    _changed_check,
    _clip,
    _digest,
    _edit_texts,
    _edited_content,
    _failed,
    _listing,
    _read_text,
)
from meitapo.app.tasks import Task

if TYPE_CHECKING:
    from meitapo.app.chat.service import ChatService


def _record_change(
    self: ChatService, chat: Chat, call: ToolCall, changed: builtins.list[Path], touched: dict[Path, str | None]
) -> None:
    """An applied change: the file to check, and its text before the task (to review)."""
    assert call.change is not None
    # The file really written: an edit whose text was in another file changed that one
    # (Toolbox.owner_of), not the path the call named.
    record: Change | None
    try:
        record = self.changes.get(call.change.id)
        written: Path | None = Path(record.path)
    except ChangeError:  # the record is gone: the path as shown on the call
        record, written = None, self._located(chat, call.change.path)
    if written is not None:
        changed.append(written)
        if written.suffix in facts.CODE_SUFFIXES and written not in touched:
            # Without the text before, the file is reviewed whole, as a new one.
            touched[written] = record.before if record is not None else None


def _earlier_work(self: ChatService, chat: Chat, changed: builtins.list[Path], touched: dict[Path, str | None]) -> _Earlier:
    """What a resumed task did before it stopped, from its messages: the files it changed
        (still to check and review), the repair it is in, its handoffs and review rounds."""
    earlier = _Earlier()
    for message in self._current(chat):
        if message.kind == "handoff":
            earlier.handoffs += 1
            d = message.detail
            if "repro" in d and earlier.repro is None:
                earlier.repro = (Path(d["repro"]), d.get("repro_command", ""))
                try:
                    earlier.checks = json.loads(d.get("checks") or "{}")
                except ValueError:
                    earlier.checks = {}
        elif message.kind == "supervisor" and message.detail.get("round"):
            earlier.reviews += 1
        elif message.kind == "hook":
            earlier.end_rounds += 1
        for call in message.tool_calls:
            if call.name in CONTROL_TOOLS or call.name in (taskplan.TOOL, userhooks.TOOL):
                continue
            earlier.acted = earlier.acted or not call.app  # the model's own call
            earlier.worked = earlier.worked or (
                (call.command is not None and call.command.status == "done")
                or (call.change is not None and call.change.status == "applied")
                or (call.mcp is not None and call.mcp.status == "done")
            )
            if call.change is not None and call.change.status == "applied":
                self._record_change(chat, call, changed, touched)
    return earlier


def _current(chat: Chat) -> builtins.list[Message]:
    """The running task's messages: from the user's last request on."""
    start = max((i for i, m in enumerate(chat.messages) if m.role == "user"), default=0)
    return chat.messages[start:]


def _carry_plan(self: ChatService, chat: Chat) -> None:
    """A new request in a chat whose earlier plan has steps not done: the plan goes in
        as a note (see PLAN_CARRIED), before the answer being made. Kept in the chat, so the
        history stays the same at every step."""
    start = max((i for i, m in enumerate(chat.messages) if m.role == "user"), default=0)
    earlier = taskplan.latest(chat.messages[:start])
    if not earlier or not taskplan.open_steps(earlier):
        return
    note = Message(
        role="note", kind="plan", detail={"plan": taskplan.view(earlier)},
        content=PLAN_CARRIED.format(plan=taskplan.render(earlier)),
    )  # fmt: skip
    at = len(chat.messages) - (1 if chat.messages and chat.messages[-1].status == "streaming" else 0)
    chat.messages.insert(at, note)
    self._touch(chat)


def _update_plan(self: ChatService, chat: Chat, answer: Message, call: ToolCall, idle: bool) -> None:
    """An update_plan call: the plan as kept, or why it was not."""
    self._doing(chat, call)
    if idle:
        left = taskplan.open_steps(taskplan.latest(self._current(chat)) or [])
        then = PLAN_NEXT.format(step=left[0].step) if left else PLAN_ALL_DONE
        return self._finish(chat, answer, call, "error", PLAN_IDLE.format(next=then))
    try:
        steps, changed = taskplan.parse(call.arguments)
    except taskplan.PlanError as exc:
        return self._finish(chat, answer, call, "error", f"Error: {exc}.")
    call.detail = {"plan": taskplan.view(steps)}  # as kept: statuses read, one in progress
    self._finish(chat, answer, call, "done", taskplan.result(steps, changed))
    task = self._running
    if task is not None and task.chat_id == chat.id:
        task.plan_done, task.plan_total = sum(s.status == "done" for s in steps), len(steps)
        self.tasks.save()
        self._publish_tasks()


def _shorten_if_full(self: ChatService, chat: Chat, force: bool = False) -> bool:
    """Put a checkpoint into a chat whose last step filled most of the model's context:
        what is before it is sent short from now on (see `history`). `force`: the model's
        server refused the prompt as too long. True when a checkpoint went in."""
    messages = chat.messages
    end = len(messages) - (1 if messages and messages[-1].status == "streaming" else 0)  # not the answer being made
    context = self._context()
    measured = [m.stats for m in messages[:end] if m.role == "assistant" and m.stats is not None]
    if not force:
        if not context or not measured or measured[-1].context_used < SHORTEN_AT * context:
            return False
    starts = [i for i in range(end) if messages[i].role == "user"]
    if not starts:
        return False
    start = starts[-1]
    prior = max((i for i in range(end) if messages[i].kind == "checkpoint"), default=-1)
    now = measured[-1].context_used if measured else 0
    if not force and prior >= 0 and start <= prior + 1 and now < SHORTEN_ALWAYS * context:
        # A checkpoint of this task already (in it, or put right before its request): one
        # more only once enough was added since, measured after that one; an earlier
        # task's sizes say nothing of this one.
        since = next((m.stats for m in messages[prior:end] if m.role == "assistant" and m.stats is not None), None)
        if since is not None and now - since.context_used < SHORTEN_GAIN * context:
            return False  # little added since the last one: shortening again gains nothing
    at = end - KEEP_WHOLE
    if at <= max(prior, start) + 1:
        # The task's own steps are too few to shorten: shorten the earlier tasks, if
        # some are not behind a checkpoint yet.
        if not any(prior < i for i in starts[:-1]):
            return False
        at = start
    messages.insert(at, Message(role="note", kind="checkpoint"))
    self._seen.pop(chat.id, None)  # what was read is a line now: read again before a rewrite
    self._touch(chat)
    return True


def _breaks_check(
    self: ChatService, chat: Chat, call: ToolCall, repro: tuple[Path, str] | None, checks: dict[str, builtins.list[str]]
) -> str | None:
    """The failed check line a write or edit of the model's would change, or None."""
    policy = self._policy_for(chat.id)
    if not checks or repro is None or policy is None or call.name not in ("write_file", "edit_file"):
        return None
    try:
        located = policy.locate(_call_path(call))
    except PathError:
        return None
    content = _edited_content(located, call)
    if content is None and call.name == "edit_file":
        # The edit tool makes it in the one file that has the text (see Toolbox.owner_of).
        old, new = _edit_texts(call)
        owner = Toolbox(policy, self.changes, chat.id).owner_of(located, old)
        current = _read_text(owner) if owner is not None else None
        if owner is None or current is None:
            return None
        located, content = owner, current.replace(old, new, 1)
    return None if content is None else _changed_check(located, repro[0], content, checks)


def _wants_build(self: ChatService, chat: Chat, request: str) -> bool:
    """A request to create a new project. The words say so, and the disk does not say
        otherwise: a request that names an existing folder or file of code is about that
        code, whatever verbs it uses ("make test fails in ~/x" is not "make me a project")."""
    policy = self._policy_for(chat.id)
    if policy is None or not guided.wants_new_files(request):
        return False
    for named in guided.named_paths(request):
        try:
            path = policy.locate(named)
        except PathError:
            continue
        if path.is_file() or (path.is_dir() and path != policy.home and facts.code_files(path)):
            return False
    return True


async def _look(self: ChatService, chat: Chat, answer: Message, request: str) -> bool:
    """Open the folders and files the request names, as the app's own calls, so the
        model starts from what is there instead of guessing (or asking). Reads outside
        trusted folders still ask the user. True if anything was opened."""
    policy = self._policy_for(chat.id)
    if policy is None:
        return False
    opened = 0
    for named in guided.named_paths(request):
        try:
            path = policy.locate(named)
        except PathError:
            continue
        if path == policy.home or not (path.is_dir() or path.is_file()):
            continue
        if path == policy.base and self._outline(chat, answer, policy):
            opened += 1  # the project's own folder: its map, not its top level
            if opened == MAX_LOOKS:
                break
            continue
        call = await self._tool(chat, answer, "list_dir" if path.is_dir() else "read_file", path=named)
        if call.status == "rejected":
            break
        self._mark_seen(chat, call)
        opened += 1
        if opened == MAX_LOOKS:
            break
    if not opened:
        return False
    answer.status = "done"
    self._save(chat)
    self._publish_message(chat, answer)
    return True


def _outline(self: ChatService, chat: Chat, answer: Message, policy: Policy) -> bool:
    """A project's map at the start of a task in its chat: its code files and what each
        defines, as the app's own step. The model starts from what is written, not from a
        folder's top level (`app/`, `templates/`) and its own guess. True if shown."""
    root = policy.base
    if root is None or not root.is_dir() or policy.check_read(root) is not None:
        return False
    text = facts.outline(root)
    if not text:
        return False
    call = ToolCall(id=_id(), name="project_outline", arguments=json.dumps({"path": policy.show(root)}, ensure_ascii=False), app=True)
    answer.tool_calls.append(call)
    self._finish(chat, answer, call, "done", _clip(text, OUTLINE_CHARS))
    return True


async def _contract(
    self: ChatService, chat: Chat, answer: Message, request: str, before: ToolCall | None = None, show: bool = True
) -> taskcontract.Contract | None:
    """The task's contract, made once when its work starts (agent/contract.py) and shown
        as a step of the app's, before `before` (the call that starts the work). Made for the
        review when nothing made it earlier (`show` False: the review shows it, item by
        item). None when the model gave no usable one: the work goes on as before."""
    if chat.id in self._contracts:
        return self._contracts[chat.id]
    earlier = self._contract_shown(chat)
    if earlier is not None:  # a resumed task made it before the stop
        self._contracts[chat.id] = earlier
        return earlier
    base_url = self._base_url()
    if base_url is None:
        return None
    async with self._client_factory() as client:
        try:
            terms: taskcontract.Contract | None = await taskcontract.derive(client, base_url, request)
        except (structured.StructuredError, httpx.HTTPError):
            terms = None
    self._contracts[chat.id] = terms
    if terms is not None and show:
        call = ToolCall(id=_id(), name=taskcontract.TOOL, arguments="{}", app=True, detail=terms.detail())
        at = answer.tool_calls.index(before) if before in answer.tool_calls else len(answer.tool_calls)
        answer.tool_calls.insert(at, call)
        self._finish(chat, answer, call, "done", terms.text())
    return terms


def _contract_shown(chat: Chat) -> taskcontract.Contract | None:
    """The contract the current task showed (since its request), if any."""
    for message in reversed(chat.messages):
        if message.role == "user":
            return None
        for call in message.tool_calls:
            if call.name == taskcontract.TOOL and call.status == "done":
                return taskcontract.Contract.from_detail(call.detail)
    return None


def _shown_path(self: ChatService, chat: Chat, call: ToolCall) -> str:
    """The path a call names, as the user sees it."""
    try:
        named = str(json.loads(call.arguments or "{}").get("path") or "")
    except (ValueError, AttributeError):
        return "the file"
    located = self._located(chat, named)
    policy = self._policy_for(chat.id)
    return policy.show(located) if located is not None and policy is not None else (named or "the file")


def _unread(self: ChatService, chat: Chat, call: ToolCall) -> str | None:
    """Why a write of the model's may not overwrite a file (see UNREAD), or None."""
    policy = self._policy_for(chat.id)
    if call.name != "write_file" or policy is None:
        return None
    try:
        path = policy.locate(str(json.loads(call.arguments or "{}").get("path") or ""))
    except (PathError, ValueError, AttributeError):
        return None  # the tool says what is wrong with it
    text = _read_text(path) if path.is_file() else None
    if not text or not text.strip() or self._seen.get(chat.id, {}).get(path) == _digest(text):
        return None
    names = facts.top_level_names(text)
    shown = ", ".join(names[:20]) + (", …" if len(names) > 20 else "") if names else "no top-level names"
    return UNREAD.format(path=policy.show(path), lines=len(text.splitlines()), names=shown)


def _located(self: ChatService, chat: Chat, path: str) -> Path | None:
    policy = self._policy_for(chat.id)
    try:
        return policy.locate(path) if policy is not None else None
    except PathError:
        return None


def _cosmetic(self: ChatService, call: ToolCall) -> bool:
    """Whether an applied change touched only comments and blank space."""
    try:
        change = self.changes.get(call.change.id) if call.change is not None else None
    except ChangeError:
        return False
    return (
        change is not None and change.before is not None
        and codecheck.same_code(Path(change.path), change.before, change.after)
    )  # fmt: skip


def _mark_seen(self: ChatService, chat: Chat, call: ToolCall) -> None:
    """The file a finished read or write left in front of the model, as it is now."""
    written = call.change is not None and call.change.status == "applied"
    if call.status != "done" or not (call.name == "read_file" or written):
        return
    policy = self._policy_for(chat.id)
    if written and call.change is not None:
        try:
            path: Path | None = Path(self.changes.get(call.change.id).path)  # wherever the call pointed
        except ChangeError:
            return
    else:
        try:
            path = policy.locate(str(json.loads(call.arguments or "{}").get("path") or "")) if policy else None
        except (PathError, ValueError, AttributeError):
            return
    text = _read_text(path) if path is not None and path.is_file() else None
    if path is not None and text is not None:
        self._seen.setdefault(chat.id, {})[path] = _digest(text)


def _named_folder(self: ChatService, chat: Chat, request: str) -> Path | None:
    """The first existing folder the request names (a named file's folder), not home."""
    policy = self._policy_for(chat.id)
    if policy is None:
        return None
    for named in guided.named_paths(request):
        try:
            path = policy.locate(named)
        except PathError:
            continue
        folder = path if path.is_dir() else path.parent if path.is_file() else None
        if folder is not None and folder != policy.home and folder.is_relative_to(policy.home):
            return folder
    return None


def _known_check(self: ChatService, chat: Chat) -> Task | None:
    """The running task, when the app knows the command that shows its problem (a fix of a preview)."""
    task = self._running
    return task if task is not None and task.chat_id == chat.id and task.check else None


def _answers_a_question(self: ChatService, chat: Chat, check: Task) -> bool:
    """The running fix of a preview is the user's reply in it (send() carried the check), not its start."""
    return sum(task.check == check.check for task in self.tasks.of_chat(chat.id)) > 1


def _project_folder(self: ChatService, chat: Chat) -> Path | None:
    project, policy = self._project_of(chat), self._policy_for(chat.id)
    if project is None or policy is None:
        return None
    try:
        return project_files.root_of(Path(project[0].path), policy)
    except PathError:
        return None


async def _repair(
    self: ChatService, chat: Chat, answer: Message, request: str, folder: Path, check: Task | None = None
) -> tuple[str, CheckResult] | None:
    """A repair in a named folder, led by the app as a build is: the model names the
        command that shows the problem (one narrow question), the app runs it in a trial
        copy and debugs it (exact fixes, a diagnosis, one action, run again). Returns the
        command and how it ended; None when no command could be found (the free loop
        takes the task).

        `check` (a fix of a preview): its command is known and starts a server, so the model is not
        asked for one. None too when the check finds nothing wrong before anything was changed (a chosen command
        such as `docker compose ps` passes whatever is broken), or passes without having made a request the
        report is about: the free loop takes the report."""
    policy = self._policy_for(chat.id)
    base_url = self._base_url()
    if policy is None or base_url is None:
        return None
    shown = policy.show(folder)
    command, ran = (check.check, check.ran) if check else ("", False)
    async with self._client_factory() as client:
        if not command:
            try:
                command = await guided.repro_command(client, base_url, request, shown, _listing(folder))
            except (guided.GuidedError, httpx.HTTPError):
                return None
        if not command:
            return None
        plan = guided.Plan(folder=shown, files=[], start=command, kind="server" if check else "program")
        result = await self._guided_check(chat, answer, client, base_url, request, plan, {}, ran=ran)
    if check and not any(c.status == "error" for m in chat.messages for c in m.tool_calls):
        return None
    made = [c for m in self._current(chat) for c in m.tool_calls]
    if not check and not result.problem and not any(_failed(c) or c.status == "rejected" for c in made):
        how = NOT_SHOWN_HOW["unfinished" if result.unfinished else "passed"].format(command=command)
        detail = {"command": command, **({"unfinished": "1"} if result.unfinished else {})}
        self._add_note(chat, result.answer, Message(
            role="note", kind="not_shown", detail=detail, content=NOT_SHOWN.format(how=how),
        ))  # fmt: skip
        return None
    if self._missed(chat, result):
        return None
    return command, result


def _missed(self: ChatService, chat: Chat, result: CheckResult) -> bool:
    """A fix of a preview passed without making a request its report is about: the model is told, once."""
    check = self._known_check(chat)
    if check is None or result.problem or result.reached is None:
        return False
    missed = ", ".join(wanted for wanted in check.faults if wanted not in result.reached)
    if not missed or any(m.kind == "unreached" for m in self._current(chat)):
        return False
    note = Message(role="note", kind="unreached", detail={"requests": missed}, content=UNREACHED.format(requests=missed))
    self._add_note(chat, result.answer, note)
    return True


def _stuck(self: ChatService, chat: Chat, reason: str, after: Message | None = None, failure: str = "") -> None:
    """Tell the model to stop trying and finish: report or ask (see STUCK). The last
        failure is repeated in the note: a small model reports what the note says, and
        without it may invent a result the failed step never gave."""
    content = STUCK.format(reason=STUCK_REASONS[reason])
    if failure.strip():
        content += (STUCK_REVIEW if reason == "review_failed" else STUCK_FAILURE).format(output=failure.strip())
    note = Message(role="note", kind="stuck", detail={"reason": reason}, content=content)
    if after is not None:
        self._add_note(chat, after, note)
    else:
        chat.messages.append(note)
        self._touch(chat)


def _handoff(self: ChatService, chat: Chat, result: CheckResult, repro: dict[str, str] | None = None) -> None:
    """An unsolved check goes back to the model, with the last failure, to debug with
        the tools like a developer would (read, run, edit, run again). A repair's handoff
        keeps what the repair found (`repro`: its folder, command and the failing checks)."""
    output = "\n".join(result.output.strip().splitlines()[-25:])
    reason = HANDOFF_REASONS.get(result.problem, result.problem)
    command = result.command.replace("{port}", "<a free port>") if result.server else result.command
    asks = running.asks(result.command) if result.problem == "services" else None
    said = HANDOFF_SERVICES if asks else HANDOFF_SERVER if result.server else HANDOFF
    note = Message(
        role="note", kind="handoff", detail={"reason": result.problem, "command": result.command, **(repro or {})},
        content=said.format(
            reason=reason, command=command, output=output, settings=result.settings, compose=asks.compose if asks else ""
        ),
    )  # fmt: skip
    self._add_note(chat, result.answer, note)
