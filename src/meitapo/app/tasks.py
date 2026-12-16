"""Tasks: each request the user sends, and where it is in the pipeline.

One model serves every chat, so tasks run one at a time in the order they were sent
(two at once would halve the speed of both and evict the prompt cache). A task moves
through stages the board shows as columns:

    queued -> running -> checking -> reviewing -> running -> ... -> done | stopped
                 \\-> waiting (a request waits for the user's approval) -/

`outcome` says how a finished task ended: an answer, a question to the user, an honest
report that a check still fails, or that the supervisor still finds problems after its
rounds (rejected), stopped by the user, an error, or interrupted (the app
closed while it was queued or running). A stopped or interrupted task can go on where it
stopped (`resumes` counts how often). The tasks are kept in one JSON file, newest last,
capped at MAX_KEPT.
"""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from meitapo.app.titles import title_of

Stage = Literal["queued", "running", "checking", "reviewing", "waiting", "done", "stopped"]
Outcome = Literal["", "answered", "asked", "reported", "rejected", "stopped", "error", "interrupted"]
ACTIVE: frozenset[str] = frozenset({"queued", "running", "checking", "reviewing", "waiting"})
MAX_KEPT = 300  # finished tasks kept for the board; the chats keep everything else
TITLE_LENGTH = 60


SUBJECT_LENGTH = 80


def _now() -> float:
    return time.time()


class Step(BaseModel):
    """What a running task does now, for its card: a tool and what it works on."""

    tool: str
    subject: str = ""  # a path, a command, a query or an address: data, never a sentence

    @classmethod
    def of(cls, tool: str, arguments: str) -> Step:
        try:
            args = json.loads(arguments or "{}")
        except ValueError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        subject = next((str(args[k]) for k in ("command", "query", "url", "path", "pattern") if args.get(k)), "")
        subject = " ".join(subject.split())
        if len(subject) > SUBJECT_LENGTH:
            subject = subject[: SUBJECT_LENGTH - 1] + "…"
        return cls(tool=tool, subject=subject)


class Task(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:12])
    number: int = 0  # #1, #2, ... in the order they were sent: how the user refers to a task
    chat_id: str
    request: str  # the user's message, sent to the chat when the task starts
    message_id: str = ""  # that message in the chat, once started
    thinking: bool = False
    check: str = ""  # the command that shows the problem, when the app knows it (a fix of a preview)
    ran: bool = False  # that command has started the project here: its dependencies are there
    faults: list[str] = Field(default_factory=list)  # the requests that answered wrongly ("GET /x")
    stage: Stage = "queued"
    # While `waiting`: the stage it waits in (the board keeps the card in that column).
    waiting_in: Literal["running", "checking"] | None = None
    checked: bool = False  # the app checked the work (ran it, its tests) on the way
    reviewed: bool = False  # the supervisor reviewed the work on the way
    step: Step | None = None  # the tool call running now
    steps: int = 0  # tool calls made so far
    plan_done: int = 0  # steps of the model's plan marked done (agent/plan.py); 0 of 0: no plan
    plan_total: int = 0
    first_at: float | None = None  # when the user put it "next" in the queue; None: in the order it was sent
    resumes: int = 0  # times it went on after a stop or after Meitapo closed
    auto_resumes: int = 0  # of those, by itself when Meitapo opened again (ChatService._restore)
    outcome: Outcome = ""
    created: float = Field(default_factory=_now)
    started: float | None = None
    finished: float | None = None

    @property
    def active(self) -> bool:
        return self.stage in ACTIVE

    @property
    def title(self) -> str:
        return title_of(self.request, TITLE_LENGTH)

    def view(self) -> dict:
        return self.model_dump(mode="json", exclude={"request"}) | {"title": self.title, "request": self.request}


class TaskStore:
    """The tasks, in the order they were sent, saved after every change."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.tasks: list[Task] = []
        self.interrupted: list[Task] = []  # waiting or running when Meitapo closed (see ChatService)
        self._load()

    def _load(self) -> None:
        try:
            raw = self.path.read_text()
        except OSError:
            return
        try:
            data = TaskList.model_validate_json(raw)
        except ValueError:
            return  # a damaged file must not stop the app
        for task in data.tasks:
            if task.active:
                # The app closed while it waited or ran. ChatService decides whether it goes on.
                task.stage, task.outcome, task.waiting_in, task.step = "stopped", "interrupted", None, None
                task.finished = task.finished or _now()
                self.interrupted.append(task)
        self.tasks = data.tasks

    def save(self) -> None:
        finished = [t for t in self.tasks if not t.active]
        if len(finished) > MAX_KEPT:
            drop = {t.id for t in finished[: len(finished) - MAX_KEPT]}
            self.tasks = [t for t in self.tasks if t.id not in drop]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(TaskList(tasks=self.tasks).model_dump_json())
        tmp.replace(self.path)

    def add(
        self, chat_id: str, request: str, thinking: bool, check: str = "", ran: bool = False, faults: Sequence[str] = ()
    ) -> Task:  # fmt: skip
        number = max((t.number for t in self.tasks), default=0) + 1
        task = Task(
            number=number, chat_id=chat_id, request=request, thinking=thinking, check=check, ran=ran, faults=list(faults)
        )  # fmt: skip
        self.tasks.append(task)
        self.save()
        return task

    def get(self, task_id: str) -> Task | None:
        return next((t for t in self.tasks if t.id == task_id), None)

    def queued(self) -> list[Task]:
        """The waiting tasks in the order they run: the one the user put next most recently first,
        then the rest in the order they were sent. Putting a task next again moves it to the front."""
        waiting = [t for t in self.tasks if t.stage == "queued"]
        return sorted(waiting, key=lambda t: (t.first_at is None, -(t.first_at or 0.0), t.number))

    def of_chat(self, chat_id: str) -> list[Task]:
        return [t for t in self.tasks if t.chat_id == chat_id]

    def forget_chat(self, chat_id: str) -> None:
        self.tasks = [t for t in self.tasks if t.chat_id != chat_id]
        self.save()

    def views(self) -> list[dict]:
        return [t.view() for t in self.tasks]


class TaskList(BaseModel):
    tasks: list[Task] = []
