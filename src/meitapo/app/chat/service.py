"""ChatService: the chats and the queue of tasks, and the pieces of the agent loop it takes from its sibling modules."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from pathlib import Path

import httpx

from meitapo import tomodel
from meitapo.agent import contract as taskcontract, hooks as userhooks, mcp, permissions, sandbox, web
from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app import projects as _projects, titles as _titles
from meitapo.app.chat import access, checks, execution, projects, review, steps, stream, turn
from meitapo.app.chat.calls import _clean
from meitapo.app.chat.models import Chat, ChatError, Decision, Message, ToolCall, _now, title_of
from meitapo.app.chat.notes import (
    AUTO_RESUMES,
    INTERRUPTED_RUNNING,
    NAME_ASK,
    NAME_REQUEST_CHARS,
    NAME_TOKENS,
    RESTART_POLL,
    RESUMED,
    TITLE_LENGTH,
)
from meitapo.app.chat.support import _outcome
from meitapo.app.events import EventBus
from meitapo.app.projects import ProjectError, ProjectStore
from meitapo.app.reviewer import Helper
from meitapo.app.tasks import Step, Task, TaskStore
from meitapo.files import write_whole
from meitapo.paths import data_dir
from meitapo.running import Watcher


log = logging.getLogger(__name__)


class ChatService:
    def __init__(
        self,
        bus: EventBus,
        base_url: Callable[[], str | None],
        root: Path | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        policy: Callable[[], Policy] | None = None,
        trust: Callable[[Path], None] = lambda folder: None,
        language: str | None = None,
        changes: ChangeLog | None = None,
        auto_decide: Callable[[ToolCall], Decision] | None = None,
        web_client: Callable[[], httpx.Client] | None = None,
        search_key: Callable[[], str] = lambda: "",
        about: Callable[[], str] = lambda: "",
        tasks: TaskStore | None = None,
        projects: ProjectStore | None = None,
        user_instructions: Callable[[], str] = lambda: "",
        context: Callable[[], int] = lambda: 0,
        supervise: bool = False,
        command_rules: Callable[[], Sequence[permissions.CommandRule]] = lambda: (),
        hooks: Callable[[], Sequence[userhooks.Hook]] = lambda: (),
        keep_rules: Callable[[Sequence[permissions.CommandRule]], None] = lambda rules: None,
        mcp_hub: mcp.McpHub | None = None,
        keep_mcp_tool: Callable[[str, str], None] = lambda server, tool: None,
        resume_interrupted: bool = False,
        name_chats: bool = False,
        reviewer: Callable[[], AbstractContextManager[Helper | None]] | None = None,
        sandbox_probe: Callable[[], sandbox.Probe] | None = None,
        containers: Watcher | None = None,
    ) -> None:
        self.bus = bus
        self._base_url = base_url  # the model server, or None while it is not ready
        # Whether commands can run in a sandbox (agent/sandbox.py); the default looks the probe up
        # when it is needed (tests replace it).
        self._probe_sandbox = sandbox_probe or (lambda: sandbox.probe())
        self._sandbox_found: sandbox.Probe | None = None  # probed once, at the first command
        self._containers = containers  # looks at what a command's containers came to; None: not looked at
        self.root = root or data_dir() / "chats"
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None)))
        self._policy = policy  # None: no tools at all
        self._trust = trust  # remember a folder the user allowed "always"
        self._command_rules = command_rules  # the user's rules for commands, read at each command
        self._hooks = hooks  # the user's checks at points of the work (agent/hooks.py), read each time
        self._keep_rules = keep_rules  # remember rules the user made from a command card
        self._mcp_hub = mcp_hub  # the MCP servers the user added (agent/mcp.py)
        self._keep_mcp_tool = keep_mcp_tool  # remember a tool the user allowed "always"
        # chat id -> the MCP tools its task was started with, by the name the model calls:
        # the same set for the whole task (the tools are in the prompt the cache keys on).
        self._mcp: dict[str, dict[str, mcp.McpTool]] = {}
        self._language = language  # the language answers should be in
        self._about = about  # facts about the running model, for the model itself
        self._user_instructions = user_instructions  # the user's own instructions (settings)
        self._context = context  # the running model's context size in tokens (0: unknown)
        self._rules: dict[str, str] = {}  # chat id -> instructions read when its task started
        # chat id -> files whose content the model has in front of it (path -> digest): read
        # or written in this task, since its last checkpoint (see UNREAD).
        self._seen: dict[str, dict[Path, str]] = {}
        self._starts: dict[str, Path] = {}  # chat id -> where its task's relative paths start (Policy.start)
        # chat id -> its task's contract (agent/contract.py); None: asked, and none came back
        self._contracts: dict[str, taskcontract.Contract | None] = {}
        self._contract_edits: dict[str, taskcontract.Contract] = {}  # chat id -> edited, not yet said
        self._supervise_on = supervise  # review the work of tasks that change code (agent/supervisor.py)
        # A stronger model for that review, started for it (app/reviewer.py); None or a
        # session that gives None: the main model reviews with a fresh context.
        self._reviewer = reviewer
        self._granted: dict[str, set[Path]] = {}  # chat id -> folders allowed once
        self.changes = changes or ChangeLog()
        self._chats: dict[str, Chat] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        # Deleted while a task ran: its cancelled task's cleanup must not write it back
        # (a deleted chat came back on the next launch).
        self._deleted: set[str] = set()
        self._approvals: dict[str, asyncio.Future[Decision]] = {}  # tool call id -> user's decision
        self._auto_approve: set[str] = set()  # chats where the user allowed everything for this task
        # Decides requests without a person: only for unattended evaluation runs (meitapo
        # eval), which confine it to their own folder. The app never sets it.
        self._auto_decide = auto_decide
        # Searches and pages; redirects are followed by hand, each hop checked (agent/web.py).
        self._web_client = web_client or web.client
        self._search_key = search_key  # read at each search, so a key set in the settings counts at once
        # Every request is a task; one runs at a time, the rest wait in order (app/tasks.py).
        self.tasks = tasks or TaskStore(self.root.parent / "tasks.json")
        # Which list of the tasks is newer, for the window (its state and the events may
        # arrive out of order). Counted from the clock, so a core started again counts on
        # from above the one before it.
        self.tasks_revision = time.time_ns() // 1_000_000
        self._running: Task | None = None
        self._guesses: dict[str, tuple[str, str]] = {}  # project -> (what the model read, the command it said)
        self._guessing: dict[str, asyncio.Task[str]] = {}
        # Projects and their features group chats (app/projects.py).
        self.projects = projects or ProjectStore(self.root.parent / "projects.json")
        self._resumed: dict[str, str] = {}  # task id -> what stopped it, until it goes on
        # The model is started again after the computer slept (runtime "model_restart"):
        # nothing starts until it is ready, and the task it cut short goes on after it.
        self._restarting = False
        self._slept: set[str] = set()  # task ids that go on once the model is back
        self._stopped_by: dict[str, str] = {}  # chat id -> who stopped its task (STOPPED), while it ends
        self._name_chats = name_chats  # the model names a chat after its first request (the app)
        self._naming: set[asyncio.Task[None]] = set()  # kept until done (the loop holds weak refs)
        self._load()
        # The app's own tasks go on after it closed; an eval sitting starts clean (its round
        # shares one tasks.json, and an old scenario must not run in a new one's time).
        if resume_interrupted:
            self._restore()
        self.tasks.interrupted = []
        self._previewed: set[tuple[str, str]] = set()  # preview states already taken into account
        bus.listen("previews", self._on_previews)
        bus.listen("runtime", self._on_runtime)
        bus.listen("model_restart", lambda event: self.model_restarting())
        bus.listen("model_restarted", lambda event: self.model_restarted())

    def _on_runtime(self, event: dict) -> None:
        if event.get("state", {}).get("phase") == "ready":
            self.model_ready()

    # -- storage --------------------------------------------------------------

    def _load(self) -> None:
        if not self.root.is_dir():
            return
        for path in self.root.glob("*.json"):
            try:
                chat = Chat.model_validate_json(path.read_text())
            except (OSError, ValueError):
                continue  # a damaged file must not stop the app
            if "named" not in chat.model_fields_set:
                # Saved before chats knew who named them: a title that is not its request's
                # line is the user's (rename), and the model must not replace it.
                first = next((m.content for m in chat.messages if m.role == "user"), "")
                chat.named = "request" if not chat.title or chat.title == title_of(first) else "user"
            for message in chat.messages:  # interrupted by a crash or quit
                if message.status == "streaming":
                    message.status = "stopped"
                for call in message.tool_calls:
                    if call.command and call.command.status == "running":  # it ran, maybe in part
                        call.command = call.command.model_copy(update={"status": "interrupted"})
                        call.status, call.output = "rejected", INTERRUPTED_RUNNING
                    elif call.status in ("running", "awaiting"):
                        call.status, call.output = "rejected", "Interrupted before it ran."
            self._chats[chat.id] = chat

    def _restore(self) -> None:
        """Tasks that waited or ran when Meitapo closed go on once the model is ready: a
        waiting one keeps its turn, a running one continues where it stopped. Up to
        AUTO_RESUMES times each; after that it stays interrupted (the user may resume it), and
        the chat's requests after it wait too: one of them starting first would make it
        impossible to go on with."""
        held: set[str] = set()  # chats whose interrupted task waits for the user
        for task in self.tasks.interrupted:
            if task.chat_id in held:
                continue
            if task.auto_resumes < AUTO_RESUMES and self._resumable(task):
                self._requeue(task, "interrupted")
                if task.message_id:
                    task.auto_resumes += 1
            elif task.message_id:
                held.add(task.chat_id)
        self.tasks.save()

    def model_ready(self) -> None:
        """The model is ready (again): waiting tasks may start."""
        self._pump()

    def model_restarted(self) -> None:
        """The start after a sleep is over, whatever came of it (a failure is the runtime's
        to say): what waited on it goes on. Only this ends the wait: the runtime says
        "ready" for other changes too, while the old model may still hang."""
        self._restarting = False
        self._pump()

    def model_restarting(self) -> None:
        """The model is being started again because the computer slept (decision 70): a
        request to it may never end. The running task stops (a review with it) and goes
        on once the model is ready, after a note (its card tells the user why). One that
        waits for the user keeps waiting, and its answer goes on once the model is back.
        Nothing else starts meanwhile."""
        self._restarting = True
        task = self._running
        running = self._tasks.get(task.chat_id) if task is not None else None
        if task is None or task.stage == "waiting" or running is None or running.done():
            return
        self._slept.add(task.id)
        self._stopped_by[task.chat_id] = "slept"
        running.cancel()

    async def wait_cut(self) -> None:
        """Until the task a restart cut short has ended (a review it ran has closed its
        session); one that waits for the user may go on waiting."""
        while self._running is not None and self._running.stage != "waiting":
            await asyncio.sleep(RESTART_POLL)

    def _save(self, chat: Chat) -> None:
        if chat.id in self._deleted:
            return
        write_whole(self.root / f"{chat.id}.json", chat.model_dump_json())

    # -- queries --------------------------------------------------------------

    def list(self) -> list[dict]:
        return [c.summary() for c in sorted(self._chats.values(), key=lambda c: c.updated, reverse=True)]

    def get(self, chat_id: str) -> Chat:
        try:
            return self._chats[chat_id]
        except KeyError:
            raise ChatError(f"no chat {chat_id}", "chat.missing") from None

    def is_busy(self, chat_id: str) -> bool:
        """A request of this chat is running or waits its turn."""
        return any(t.active for t in self.tasks.of_chat(chat_id))

    # -- commands -------------------------------------------------------------

    def create(self, project: str = "", feature: str = "") -> Chat:
        return self._register(Chat(project=project, feature=feature))

    def _register(self, chat: Chat) -> Chat:
        self._chats[chat.id] = chat
        self._save(chat)
        self.bus.publish("chats", chats=self.list())
        return chat

    def rename(self, chat_id: str, title: str) -> Chat:
        """The user's own name for a task. The task of a feature is the feature: it is
        renamed with it."""
        chat = self.get(chat_id)
        text = " ".join(title.split())[: _projects.TITLE_LENGTH]
        if not text:
            raise ChatError("a task needs a title", "chat.title_empty")
        if chat.feature:
            try:
                self.update_feature(chat.feature, title=text)
            except ProjectError:
                pass  # the feature is gone; the chat keeps its own name
        if chat.title != text or chat.named != "user":
            chat.title, chat.named = text, "user"  # the model never renames it after this
            self._save(chat)
            self.bus.publish("chats", chats=self.list())
        return chat

    def delete(self, chat_id: str) -> None:
        self._deleted.add(chat_id)
        self.stop(chat_id)
        self.tasks.forget_chat(chat_id)
        self._publish_tasks()
        chat = self._chats.pop(chat_id, None)
        self._rules.pop(chat_id, None)
        self._starts.pop(chat_id, None)
        (self.root / f"{chat_id}.json").unlink(missing_ok=True)
        self.bus.publish("chats", chats=self.list())
        if chat is not None and chat.feature:
            # A feature is its chat: without it there is nothing left of the feature.
            try:
                self.projects.remove_feature(chat.feature)
            except ProjectError:
                pass
            self._publish_projects()

    def send(
        self, chat_id: str, text: str, *, thinking: bool = False, check: str = "", ran: bool = False,
        faults: Sequence[str] = (),
    ) -> Task:  # fmt: skip
        """Add the request as a task: it starts at once when nothing else runs, else it
        waits its turn (returns at once either way). Its message joins the chat when it
        starts, so a running task never sees a later request in its history."""
        text = text.strip()
        if not text:
            raise ChatError("empty message", "chat.empty")
        if self._base_url() is None:
            raise ChatError("the model is not ready yet", "model.not_ready")
        chat = self.get(chat_id)
        earlier = self.tasks.of_chat(chat_id)
        if not check and earlier and earlier[-1].check and earlier[-1].outcome == "asked":
            # The answer to a fix's question: what the fix goes on to change is checked the same way. Asked anew,
            # the model named another command (`uvicorn --reload`, no port), and the check ran that.
            check, ran, faults = earlier[-1].check, earlier[-1].ran, earlier[-1].faults
        task = self.tasks.add(chat_id, text, thinking, check, ran, faults)
        if not chat.title:
            chat.title = title_of(text)
            self._save(chat)
            self.bus.publish("chats", chats=self.list())
        self._publish_tasks()
        self._pump()
        return task

    async def wait(self, chat_id: str) -> None:
        """Until the chat has no task running or waiting (for unattended runs and tests)."""
        while self.is_busy(chat_id):
            running = self._tasks.get(chat_id)
            if self._running is not None and self._running.chat_id == chat_id and running is not None:
                await asyncio.gather(running, return_exceptions=True)
            else:
                await asyncio.sleep(0.02)

    def fix_preview(
        self, project_id: str, text: str, command: str, *, ran: bool, faults: Sequence[str] = (),
        thinking: bool = False,
    ) -> Chat:  # fmt: skip
        """A new task of a project that fixes what its preview shows wrong (decision 105): `command` is how the
        preview started it, so the app checks the fix with it and does not ask the model for one; `ran`: it did
        start, so the project's dependencies are not installed again; `faults`: the requests that answered
        wrongly ("GET /x"), which a check must have made to say they are fixed."""
        self.projects.get(project_id)  # ProjectError when it is gone
        if not text.strip():
            raise ChatError("empty message", "chat.empty")
        if self._base_url() is None:  # before a chat is made: none is left behind empty
            raise ChatError("the model is not ready yet", "model.not_ready")
        chat = self.create(project=project_id)
        self.send(chat.id, text, thinking=thinking, check=command, ran=ran, faults=faults)
        return chat

    def stop(self, chat_id: str) -> None:
        """Stop the chat's running task. Requests that wait their turn stay in the queue:
        the user stopped one task, not the ones sent after it (each has its own cancel)."""
        running = self._tasks.get(chat_id)
        if running and not running.done():
            self._forget_sleep(chat_id)
            running.cancel()

    def _forget_sleep(self, chat_id: str) -> None:
        """The user stops the task: it stays stopped, whatever stopped it before."""
        task = self._running
        if task is not None and task.chat_id == chat_id:
            self._slept.discard(task.id)
            self._stopped_by.pop(chat_id, None)

    def resume(self, task_id: str) -> Task:
        """A stopped or interrupted task goes on where it stopped: its chat keeps what it
        did, a note says it was stopped, and the model continues from there. Only the chat's
        last request can go on (a later one would be answered in between)."""
        task = self.tasks.get(task_id)
        if task is None:
            raise ChatError(f"no task {task_id}", "task.missing")
        if task.active:
            return task  # it waits or runs already
        if task.outcome not in ("stopped", "interrupted") or not self._resumable(task):
            raise ChatError("only the last request of a chat, stopped, can go on", "task.not_resumable")
        self._requeue(task, task.outcome)
        self.tasks.save()
        self._publish_tasks()
        self._pump()
        return task

    def _resumable(self, task: Task) -> bool:
        chat = self._chats.get(task.chat_id)
        if chat is None:
            return False
        if not task.message_id:
            return True  # it never started: it only takes its turn again
        last = next((m for m in reversed(chat.messages) if m.role == "user"), None)
        return last is not None and last.id == task.message_id

    def _requeue(self, task: Task, why: str) -> None:
        task.stage, task.outcome, task.finished, task.step, task.waiting_in = "queued", "", None, None, None
        task.checked = task.reviewed = False  # this run has checked and reviewed nothing yet
        task.first_at = None  # back in the order it was sent; "next" is the user's to ask again
        if task.message_id:
            task.resumes += 1
            self._resumed[task.id] = why

    def cancel(self, task_id: str) -> None:
        """Take a waiting task out of the queue, or stop it if it runs."""
        task = self.tasks.get(task_id)
        if task is None:
            raise ChatError(f"no task {task_id}", "task.missing")
        if task.stage == "queued":
            self._end(task, "stopped")
        elif task.active:
            running = self._tasks.get(task.chat_id)
            if running and not running.done():
                self._forget_sleep(task.chat_id)
                running.cancel()

    def run_next(self, task_id: str) -> Task:
        """Put a waiting task first: it starts when the running task ends. A request that an
        earlier request of its own chat is still waiting for cannot overtake it: the chat's
        messages would be answered out of order."""
        task = self.tasks.get(task_id)
        if task is None:
            raise ChatError(f"no task {task_id}", "task.missing")
        if task.stage != "queued":
            raise ChatError("only a waiting task can run next", "task.not_queued")
        if any(t.stage == "queued" and t.chat_id == task.chat_id and t.number < task.number for t in self.tasks.tasks):
            raise ChatError("an earlier request of this chat waits first", "task.chat_order")
        task.first_at = _now()
        self.tasks.save()
        self._publish_tasks()
        return task

    # -- the queue --------------------------------------------------------------

    def _pump(self) -> None:
        """Start the next waiting task when nothing runs and the model is ready."""
        if self._running is not None or self._restarting or self._base_url() is None:
            return
        for task in self.tasks.queued():
            chat = self._chats.get(task.chat_id)
            if chat is None:
                self._end(task, "interrupted")  # its chat was deleted
                continue
            answer = Message(role="assistant", status="streaming")
            resumed = bool(task.message_id)
            if resumed:
                # It ran before: it goes on where it stopped, after a note that says so.
                why = self._resumed.pop(task.id, "interrupted")
                note = Message(role="note", kind="resumed", detail={"why": why}, content=RESUMED[why])
                chat.messages += [note, answer]
                task.stage, task.started = "running", _now()  # the card counts this run's time
            else:
                question = Message(role="user", content=task.request)
                chat.messages += [question, answer]
                task.stage, task.started, task.message_id = "running", _now(), question.id
            self._running = task
            self.tasks.save()
            self._touch(chat)
            self.bus.publish("chats", chats=self.list())
            self._publish_tasks()
            self._tasks[chat.id] = asyncio.get_running_loop().create_task(self._run(task, chat, answer, resumed))
            return

    async def _run(self, task: Task, chat: Chat, answer: Message, resumed: bool = False) -> None:
        outcome = ""
        try:
            await self._turn(chat, answer, task.thinking, resumed=resumed)
        except asyncio.CancelledError:
            outcome = "stopped"
            raise
        except Exception:
            outcome = "error"
            raise
        finally:
            self._running = None
            self._stopped_by.pop(chat.id, None)
            ended = outcome or _outcome(chat, task)
            if task.id in self._slept and ended in ("stopped", "error"):
                # Cut short by the computer's sleep (stopped here, or its request failed
                # while the model started again): it goes on once the model is ready.
                self._requeue(task, "slept")
                self.tasks.save()
                self._publish_tasks()
            else:
                self._end(task, ended)
            self._slept.discard(task.id)
            try:
                if self._wants_name(chat, task) and (base_url := self._base_url()) is not None:
                    # Made now: a follow-up that starts next joins the chat at once.
                    payload = self._name_payload(chat)
                    naming = asyncio.get_running_loop().create_task(self._name(chat, base_url, payload))
                    self._naming.add(naming)
                    naming.add_done_callback(self._naming.discard)
            except Exception:  # a name is a nicety: the queue goes on without it
                log.exception("could not ask for a name for chat %s", chat.id)
            self._pump()  # the next task's request waits for the name's at the model server

    def _wants_name(self, chat: Chat, task: Task) -> bool:
        """The chat's first request is done (answered, asked, reported, rejected) and nobody named it:
        not the user, not a feature (its title is the user's)."""
        first = sum(m.role == "user" for m in chat.messages) == 1
        return (
            self._name_chats and first and chat.named == "request" and not chat.feature
            and task.outcome in ("answered", "asked", "reported", "rejected") and chat.id not in self._deleted
        )  # fmt: skip

    def _name_payload(self, chat: Chat) -> dict:
        """The request for a chat's name: the last step's request with NAME_ASK after it,
        so only the new tokens cost time."""
        payload = self._payload(chat, self._policy_for(chat.id), thinking=False, choice="none")
        request = next((m.content for m in chat.messages if m.role == "user"), "")
        quoted = " ".join(request.split())[:NAME_REQUEST_CHARS]
        payload["messages"].append({"role": "user", "content": NAME_ASK.format(request=quoted)})
        payload |= {"stream": False, "max_tokens": NAME_TOKENS}
        payload.pop("stream_options", None)
        return payload

    async def _name(self, chat: Chat, base_url: str, payload: dict) -> None:
        """The model names the chat (NAME_ASK). A reply that is not a name, or any failure,
        keeps the name from the request."""
        try:
            async with self._client_factory() as client:
                sent = tomodel.current().outgoing(payload, "name", chat.id)
                response = await client.post(f"{base_url}/v1/chat/completions", json=sent)
                response.raise_for_status()
                choice = response.json()["choices"][0]
                text = choice["message"].get("content") or ""
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            return
        if choice.get("finish_reason") == "length" or "<think" in text:
            return  # cut off, or still reasoning: not a whole name
        answer = next((m.content for m in reversed(chat.messages) if m.role == "assistant" and m.content.strip()), "")
        request = next((m.content for m in chat.messages if m.role == "user"), "")
        title = _titles.named(_clean(text), TITLE_LENGTH, answer, request)
        if title is None or chat.named != "request" or chat.id in self._deleted:
            return  # not a name, or the user named it meanwhile
        chat.title, chat.named = title, "model"
        self._save(chat)
        self.bus.publish("chats", chats=self.list())

    def _end(self, task: Task, outcome: str) -> None:
        self._resumed.pop(task.id, None)  # taken out of the queue before it went on
        task.outcome = outcome  # type: ignore[assignment]
        task.stage = "stopped" if outcome in ("stopped", "interrupted") else "done"
        task.finished, task.waiting_in, task.step = _now(), None, None
        self.tasks.save()
        self._publish_tasks()

    def _stage(self, chat: Chat, stage: str) -> str:
        """Move the chat's running task to a stage; returns the stage it was in."""
        task = self._running
        if task is None or task.chat_id != chat.id or task.stage == stage:
            return stage
        before, task.stage = task.stage, stage  # type: ignore[assignment]
        task.waiting_in = before if stage == "waiting" and before in ("running", "checking") else None
        task.checked = task.checked or stage == "checking"
        self.tasks.save()
        self._publish_tasks()
        return before

    def _doing(self, chat: Chat, call: ToolCall) -> None:
        """The running task's card says which call runs now."""
        task = self._running
        if task is not None and task.chat_id == chat.id:
            task.step, task.steps = Step.of(call.name, call.arguments), task.steps + 1
            self._publish_tasks()  # saved with the next stage change

    def _publish_tasks(self) -> None:
        self.tasks_revision += 1
        self.bus.publish("tasks", tasks=self.tasks.views(), revision=self.tasks_revision)

    # -- events ---------------------------------------------------------------------

    def _touch(self, chat: Chat) -> None:
        chat.updated = _now()
        self._save(chat)
        if chat.id not in self._deleted:  # the window would show it again
            self.bus.publish("chat", chat=chat.model_dump(mode="json"))

    def _publish_message(self, chat: Chat, message: Message) -> None:
        self.bus.publish("message", chat_id=chat.id, message=message.model_dump(mode="json"))

    # -- projects, features, previews, issues and pull requests (taken back into the class by name) (chat/projects.py)
    project_views = projects.project_views
    _publish_projects = projects._publish_projects
    new_project = projects.new_project
    rename_project = projects.rename_project
    delete_project = projects.delete_project
    _project_policy = projects._project_policy
    project_folder = projects.project_folder
    project_memory = projects.project_memory
    save_project_memory = projects.save_project_memory
    project_skills = projects.project_skills
    preview_target = projects.preview_target
    guess_start = projects.guess_start
    _ask_start = projects._ask_start
    _on_previews = projects._on_previews
    new_feature = projects.new_feature
    split_project = projects.split_project
    draft_issue = projects.draft_issue
    draft_feature_issue = projects.draft_feature_issue
    pull_source_task = projects.pull_source_task
    pull_source_feature = projects.pull_source_feature
    _changed_paths = projects._changed_paths
    pull_diff_limit = projects.pull_diff_limit
    draft_pull = projects.draft_pull
    _draft_issue = projects._draft_issue
    update_feature = projects.update_feature
    delete_feature = projects.delete_feature
    start_feature = projects.start_feature

    # -- where a task may read and write, the user's decisions on it, and undo (chat/access.py)
    _project_of = access._project_of
    _shown = access._shown
    _scope = access._scope
    _read_rules = access._read_rules
    _placed = access._placed
    _names_a_place = access._names_a_place
    decide = access.decide
    edit_contract = access.edit_contract
    _contract_call = staticmethod(access._contract_call)
    undo = access.undo

    # -- one turn of the agent loop, from the user's message to the end of the task (chat/turn.py)
    _turn = turn._turn
    _in_words = turn._in_words

    # -- what the loop does around the steps of a turn: look, outline, contract, repair, handoff (chat/steps.py)
    _record_change = steps._record_change
    _earlier_work = steps._earlier_work
    _current = staticmethod(steps._current)
    _carry_plan = steps._carry_plan
    _update_plan = steps._update_plan
    _shorten_if_full = steps._shorten_if_full
    _breaks_check = steps._breaks_check
    _wants_build = steps._wants_build
    _look = steps._look
    _outline = steps._outline
    _contract = steps._contract
    _contract_shown = staticmethod(steps._contract_shown)
    _shown_path = steps._shown_path
    _unread = steps._unread
    _located = steps._located
    _cosmetic = steps._cosmetic
    _mark_seen = steps._mark_seen
    _named_folder = steps._named_folder
    _known_check = steps._known_check
    _answers_a_question = steps._answers_a_question
    _project_folder = steps._project_folder
    _repair = steps._repair
    _missed = steps._missed
    _stuck = steps._stuck
    _handoff = steps._handoff

    # -- the supervisor's and the reviewer's rounds, and the check from the outside (chat/review.py)
    _reply_of = review._reply_of
    _supervise = review._supervise
    _review_round = review._review_round
    _app_changes = review._app_changes
    _mark_question = review._mark_question
    _question = review._question
    _verify = review._verify

    # -- the request to the model and its streamed answer (chat/stream.py)
    _payload = stream._payload
    _stream = stream._stream
    _policy_for = stream._policy_for
    _ask = stream._ask
    _rule_scope = stream._rule_scope
    _finish = stream._finish

    # -- the guided check, the debug loop and the trial run of a project (chat/checks.py)
    _guided = checks._guided
    _tool = checks._tool
    _guided_write = checks._guided_write
    _usage_script = checks._usage_script
    _guided_check = checks._guided_check
    _check_and_debug = checks._check_and_debug
    _trial = checks._trial
    _remember_start = checks._remember_start
    _run_hint = checks._run_hint
    _add_note = checks._add_note
    _next_answer = checks._next_answer
    _remedy_content = staticmethod(checks._remedy_content)

    # -- running the tools the model called: commands, hooks, MCP, writes (chat/execution.py)
    _run_tools = execution._run_tools
    _run_one = execution._run_one
    _after_write = execution._after_write
    _run_hook = execution._run_hook
    _sandbox_result = execution._sandbox_result
    _change_card = execution._change_card
    _sandbox_state = staticmethod(execution._sandbox_state)
    _execute = execution._execute
    _built = execution._built
    _hooks_failed = execution._hooks_failed
    _end_hooks = execution._end_hooks
    _mcp_tools = execution._mcp_tools
    _run_mcp = execution._run_mcp
    _cut_short = execution._cut_short
    _run_tool = execution._run_tool
    _containers_after = execution._containers_after
    _live_output = execution._live_output
