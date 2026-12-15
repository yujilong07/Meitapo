"""Tasks and the queue: one request runs at a time, in order, through visible stages."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
from pathlib import Path

import httpx
import pytest
from scripted import Model, call, sse, words

from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy, Workspace
from meitapo.app.chat import AUTO_RESUMES, STOPPED, Chat, ChatError, ChatService, Message
from meitapo.app.events import EventBus
from meitapo.app.tasks import Step, Task, TaskList, TaskStore


class RecordingBus(EventBus):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict] = []

    def publish(self, kind: str, **data: object) -> None:
        self.events.append({"type": kind, **data})

    def stages(self) -> list[str]:
        """The running task's stage at each tasks event, without repeats."""
        out: list[str] = []
        for event in self.events:
            if event["type"] == "tasks" and event["tasks"]:
                stage = event["tasks"][-1]["stage"]
                if not out or out[-1] != stage:
                    out.append(stage)
        return out


def _asked(content: str) -> str:
    """The request a user entry carries, without the note the app adds after it (decision 48)."""
    return content.split("\n\n")[0]


def _service(tmp_path: Path, handler, bus: EventBus | None = None, **kwargs) -> ChatService:
    return ChatService(
        bus or EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)), **kwargs,
    )  # fmt: skip


def _held(gate: asyncio.Event, first: str):
    """A streamed answer that waits for the gate before it ends."""

    async def body():
        yield f"data: {json.dumps({'choices': [{'delta': {'content': first}}]})}\n\n".encode()
        await gate.wait()
        yield b"data: [DONE]\n\n"

    return body()


def test_requests_run_one_at_a_time_in_order(tmp_path: Path):
    sent: list[str] = []

    async def scenario() -> tuple[ChatService, list[str], list[str]]:
        gate = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(_asked(json.loads(request.content)["messages"][-1]["content"]))
            if len(sent) == 1:
                return httpx.Response(200, content=_held(gate, "A"))
            return httpx.Response(200, content=sse({"content": "B"}))

        service = _service(tmp_path, handler)
        first, second = service.create(), service.create()
        one = service.send(first.id, "перше")
        two = service.send(second.id, "друге")
        await asyncio.sleep(0.1)
        stages = [one.stage, two.stage]
        assert second.messages == []  # a waiting request is not in its chat yet
        assert sent == ["перше"]  # the model works on one request only
        gate.set()
        await asyncio.wait_for(service.wait(second.id), 5)
        return service, stages, [t.outcome for t in (one, two)]

    service, stages, outcomes = asyncio.run(scenario())
    assert stages == ["running", "queued"]
    assert sent == ["перше", "друге"] and outcomes == ["answered", "answered"]
    assert [t.number for t in service.tasks.tasks] == [1, 2]


def test_each_list_of_the_tasks_is_numbered_so_the_window_knows_which_is_newer(tmp_path: Path):
    """The window's state and the events reach it on different channels, so an older list
    can arrive after a newer one (a reconnect): it said "Task done" again when the task
    ended a second time in its eyes. The number says which list is newer; it starts from
    the clock, so a core started again counts on from above the one before it."""
    import time

    bus = RecordingBus()

    async def scenario() -> ChatService:
        service = _service(tmp_path, lambda request: httpx.Response(200, content=sse({"content": "Так."})), bus)
        chat = service.create()
        service.send(chat.id, "привіт")
        await asyncio.wait_for(service.wait(chat.id), 5)
        return service

    started = time.time_ns() // 1_000_000
    service = asyncio.run(scenario())
    numbers = [event["revision"] for event in bus.events if event["type"] == "tasks"]
    assert len(numbers) >= 3 and numbers == sorted(set(numbers))  # each list newer than the one before
    assert numbers[0] > started and numbers[-1] == service.tasks_revision


def test_a_second_request_in_the_same_chat_waits_and_sees_the_first_answer(tmp_path: Path):
    histories: list[list[str]] = []

    async def scenario():
        gate = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            histories.append([_asked(m["content"]) for m in json.loads(request.content)["messages"]])
            if len(histories) == 1:
                return httpx.Response(200, content=_held(gate, "відповідь"))
            return httpx.Response(200, content=sse({"content": "ще"}))

        service = _service(tmp_path, handler)
        chat = service.create()
        service.send(chat.id, "перше")
        service.send(chat.id, "друге")  # no "still answering" refusal: it waits
        await asyncio.sleep(0.1)
        gate.set()
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat

    chat = asyncio.run(scenario())
    assert histories == [["перше"], ["перше", "відповідь", "друге"]]
    assert [m.content for m in chat.messages] == ["перше", "відповідь", "друге", "ще"]


def test_a_waiting_request_can_be_cancelled_and_a_stop_starts_the_next(tmp_path: Path):
    sent: list[str] = []

    async def scenario():
        gate = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(_asked(json.loads(request.content)["messages"][-1]["content"]))
            if len(sent) == 1:
                return httpx.Response(200, content=_held(gate, "A"))
            return httpx.Response(200, content=sse({"content": "C"}))

        service = _service(tmp_path, handler)
        a, b, c = service.create(), service.create(), service.create()
        running, dropped, last = service.send(a.id, "a"), service.send(b.id, "b"), service.send(c.id, "c")
        await asyncio.sleep(0.05)
        service.cancel(dropped.id)
        service.stop(a.id)
        await asyncio.wait_for(service.wait(c.id), 5)
        return running, dropped, last, b

    running, dropped, last, b = asyncio.run(scenario())
    assert (running.stage, running.outcome) == ("stopped", "stopped")
    assert (dropped.stage, dropped.outcome) == ("stopped", "stopped") and b.messages == []
    assert (last.stage, last.outcome) == ("done", "answered")
    assert sent == ["a", "c"]  # the cancelled request never reached the model


def test_a_task_waits_for_the_user_and_its_check_is_its_own_stage(tmp_path: Path):
    """The board shows when the app checks the work and when a task waits for the user."""
    home = tmp_path / "home"
    project = home / "calc"
    project.mkdir(parents=True)
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    (project / "calc.py").write_text("def double(x):\n    return x + x + 1\n")
    (project / "check.py").write_text("from calc import double\n\nassert double(2) == 4, double(2)\nprint('PASS')\n")
    fix = {"cause": "x", "action": "edit_file", "path": "calc.py", "old": "    return x + x + 1",
           "new": "    return x + x", "content": "", "command": ""}  # fmt: skip
    model = Model([words("Виправив.")], [json.dumps({"command": f"{shlex.quote(sys.executable)} check.py"}), json.dumps(fix)])
    policy = Policy(home=home, trusted=(Workspace(path=str(home / "calc"), access="read"),),
                    private=(home / ".local" / "share" / "meitapo",))  # fmt: skip
    bus = RecordingBus()
    service = _service(tmp_path, model, bus, policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"))

    async def scenario() -> Task:
        chat = service.create()
        task = service.send(chat.id, "У ~/calc скрипт check.py падає. Виправ.")
        for _ in range(200):  # each request (trial run, the change) waits for the user
            await asyncio.sleep(0.02)
            for call_id in list(service._approvals):
                assert task.stage == "waiting"
                service.decide(chat.id, call_id, "approve")
            if not task.active:
                break
        await asyncio.wait_for(service.wait(chat.id), 5)
        return task

    task = asyncio.run(scenario())
    assert (task.stage, task.outcome) == ("done", "answered")
    assert (project / "calc.py").read_text() == "def double(x):\n    return x + x\n"
    stages = bus.stages()
    assert stages[0] == "queued" and stages[-1] == "done"
    assert "checking" in stages and "waiting" in stages
    assert stages.index("checking") < stages.index("waiting")  # the trial run waits for approval inside the check
    # The card stays in the column it waits in, and says what runs now.
    seen = [e["tasks"][-1] for e in bus.events if e["type"] == "tasks" and e["tasks"]]
    assert {t["waiting_in"] for t in seen if t["stage"] == "waiting"} >= {"checking"}
    assert all(t["waiting_in"] is None for t in seen if t["stage"] != "waiting")
    assert any(t["step"] and t["step"]["tool"] == "trial_run" for t in seen)
    assert task.checked and task.steps >= 2 and task.step is None  # finished: nothing runs now


def test_a_step_says_what_it_works_on_in_a_line():
    assert Step.of("run_command", '{"command": "pytest  -q\\n tests"}').subject == "pytest -q tests"
    assert Step.of("read_file", '{"path": "app/main.py"}').subject == "app/main.py"
    assert Step.of("web_search", '{"query": "httpx timeout"}').subject == "httpx timeout"
    assert len(Step.of("write_file", '{"path": "' + "a" * 300 + '"}').subject) == 80
    assert Step.of("list_dir", "not json").subject == "" and Step.of("x", "[1]").subject == ""


def test_how_a_task_ended(tmp_path: Path):
    def run(handler) -> Task:
        async def scenario() -> Task:
            service = _service(tmp_path / str(len(list(tmp_path.iterdir()))), handler)
            chat = service.create()
            task = service.send(chat.id, "?")
            await asyncio.wait_for(service.wait(chat.id), 5)
            return task

        return asyncio.run(scenario())

    assert run(lambda r: httpx.Response(500, content=b"out of memory")).outcome == "error"
    policy_less = run(lambda r: httpx.Response(200, content=sse({"content": "Так."})))
    assert policy_less.outcome == "answered" and policy_less.finished is not None
    asked = sse(call("ask_user", {"question": "Яку теку?"}))
    home = tmp_path / "h"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    policy = Policy(home=home, trusted=(), private=(home / ".local" / "share" / "meitapo",))

    async def ask() -> Task:
        service = _service(tmp_path / "ask", Model([asked]), policy=lambda: policy)
        chat = service.create()
        task = service.send(chat.id, "зроби щось")
        await asyncio.wait_for(service.wait(chat.id), 5)
        return task

    assert asyncio.run(ask()).outcome == "asked"


def test_tasks_left_running_by_a_closed_app_load_as_interrupted(tmp_path: Path):
    path = tmp_path / "tasks.json"
    tasks = [Task(number=1, chat_id="c", request="a", stage="waiting", waiting_in="checking", step=Step(tool="trial_run")),
             Task(number=2, chat_id="c", request="b"),
             Task(number=3, chat_id="c", request="c", stage="done", outcome="answered")]  # fmt: skip
    path.write_text(TaskList(tasks=tasks).model_dump_json())
    loaded = TaskStore(path).tasks
    assert [(t.stage, t.outcome) for t in loaded] == [
        ("stopped", "interrupted"), ("stopped", "interrupted"), ("done", "answered"),
    ]  # until ChatService decides that they go on (see the tests below)
    assert loaded[0].waiting_in is None and loaded[0].step is None
    path.write_text("{broken")
    assert TaskStore(path).tasks == []  # a damaged file does not stop the app


def test_stop_stops_a_running_command_and_its_card_says_so(tmp_path: Path):
    """Stop during a long command (npm install): the command is stopped with its group, at
    once, and its card ends as stopped, never left running with output still coming."""
    import time

    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    done = json.dumps({"waits": False, "goes_on": False, "options": []})
    # "late" comes right after the first output, before the next live update: only the end
    # result has it
    model = Model([sse(call("run_command", {"command": "echo start; sleep 0.05; echo late; sleep 30", "cwd": "~"})), words("Ок.")], [done])
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    service = _service(tmp_path, model, policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"),
                       auto_decide=lambda call: "approve")  # fmt: skip

    async def scenario():
        chat = service.create()
        task = service.send(chat.id, "Запусти.")
        for _ in range(200):
            await asyncio.sleep(0.02)
            calls = [c for m in chat.messages for c in m.tool_calls]
            if calls and calls[0].command and calls[0].command.output:
                break
        await asyncio.sleep(0.15)
        started = time.monotonic()
        service.stop(chat.id)
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat, task, time.monotonic() - started

    chat, task, took = asyncio.run(scenario())
    ran = [c for m in chat.messages for c in m.tool_calls][0]
    assert ran.command.status == "stopped" and ran.status == "rejected" and ran.command.output.split() == ["start", "late"]
    assert (task.stage, task.outcome) == ("stopped", "stopped") and took < 3


def _contents(request: httpx.Request) -> list[tuple[str, str]]:
    return [(m["role"], _asked(m["content"] or "")) for m in json.loads(request.content)["messages"]]


def test_stop_stops_only_the_running_task_and_the_next_request_still_runs(tmp_path: Path):
    """The user stopped one task, not the requests sent after it."""
    sent: list[str] = []

    async def scenario():
        gate = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(_contents(request)[-1][1])
            if len(sent) == 1:
                return httpx.Response(200, content=_held(gate, "A"))
            return httpx.Response(200, content=sse({"content": "B"}))

        service = _service(tmp_path, handler)
        chat = service.create()
        first, second = service.send(chat.id, "перше"), service.send(chat.id, "друге")
        await asyncio.sleep(0.05)
        service.stop(chat.id)
        await asyncio.wait_for(service.wait(chat.id), 5)
        return first, second

    first, second = asyncio.run(scenario())
    assert (first.stage, first.outcome) == ("stopped", "stopped")
    assert (second.stage, second.outcome) == ("done", "answered")
    assert sent == ["перше", "друге"]


def test_a_stopped_task_goes_on_where_it_stopped(tmp_path: Path):
    """Resume: no new request, the chat keeps what was done, and the model sees it with a
    note that the task was stopped; the prefix it had stays the same (the cache)."""
    requests: list[list[tuple[str, str]]] = []

    async def scenario():
        gate = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(_contents(request))
            if len(requests) == 1:
                return httpx.Response(200, content=_held(gate, "Почала"))
            return httpx.Response(200, content=sse({"content": "Готово."}))

        service = _service(tmp_path, handler)
        chat = service.create()
        task = service.send(chat.id, "зроби")
        await asyncio.sleep(0.05)
        service.stop(chat.id)
        await asyncio.wait_for(service.wait(chat.id), 5)
        stopped = (task.stage, task.outcome)
        assert service.resume(task.id) is task
        await asyncio.wait_for(service.wait(chat.id), 5)
        return service, chat, task, stopped

    service, chat, task, stopped = asyncio.run(scenario())
    assert stopped == ("stopped", "stopped")
    assert (task.stage, task.outcome, task.resumes) == ("done", "answered", 1)
    assert [m.role for m in chat.messages] == ["user", "assistant", "note", "assistant"]
    assert chat.messages[1].status == "stopped" and chat.messages[1].content == "Почала"
    assert chat.messages[2].kind == "resumed" and chat.messages[2].detail == {"why": "stopped"}
    assert task.message_id == chat.messages[0].id  # still the same request
    again = requests[1]
    assert again[: len(requests[0])] == requests[0]  # what it saw before, unchanged
    assert again[len(requests[0])][0] == "assistant" and again[len(requests[0])][1] == "Почала"
    assert again[-1][0] == "user"  # the note
    assert [m.content for m in chat.messages if m.role == "user"] == ["зроби"]


def test_only_the_last_request_of_a_chat_can_go_on(tmp_path: Path):
    async def scenario():
        gate = asyncio.Event()
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 1:
                return httpx.Response(200, content=_held(gate, "A"))
            return httpx.Response(200, content=sse({"content": "B"}))

        service = _service(tmp_path, handler)
        chat = service.create()
        first = service.send(chat.id, "перше")
        await asyncio.sleep(0.05)
        service.stop(chat.id)
        await asyncio.wait_for(service.wait(chat.id), 5)
        later = service.send(chat.id, "друге")
        await asyncio.wait_for(service.wait(chat.id), 5)
        return service, first, later

    service, first, later = asyncio.run(scenario())
    try:
        service.resume(first.id)
    except ChatError as exc:
        assert exc.code == "task.not_resumable"
    else:
        raise AssertionError("a request with a later one after it went on")
    try:
        service.resume(later.id)  # answered: nothing to go on with
    except ChatError as exc:
        assert exc.code == "task.not_resumable"
    else:
        raise AssertionError("an answered request went on")


def test_a_task_cut_short_by_the_computers_sleep_goes_on_once_the_model_is_back(tmp_path: Path):
    """2026-12-13, an RTX laptop: the lid closed while the model wrote, and after waking
    its server hung: the stream never ended. The task stops, nothing is sent while the
    model starts again, and it goes on after a note (decision 70)."""
    sent: list[list[tuple[str, str]]] = []

    async def scenario():
        never = asyncio.Event()  # the hung server: its stream never ends

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(_contents(request))
            if len(sent) == 1:
                return httpx.Response(200, content=_held(never, "Почала"))
            return httpx.Response(200, content=sse({"content": "Готово."}))

        service = _service(tmp_path, handler)
        chat = service.create()
        task = service.send(chat.id, "зроби")
        await asyncio.sleep(0.05)
        service.model_restarting()
        await asyncio.wait_for(service.wait_cut(), 2)  # what the eval waits for before it restarts
        await asyncio.sleep(0.05)
        service.model_ready()  # "ready" about something else (a choice list): the old model may hang still
        await asyncio.sleep(0.05)
        held = (task.stage, len(sent))
        service.model_restarted()
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat, task, held

    chat, task, held = asyncio.run(scenario())
    assert held == ("queued", 1)  # it waits while the model starts again
    assert (task.stage, task.outcome, task.resumes) == ("done", "answered", 1)
    assert [m.role for m in chat.messages] == ["user", "assistant", "note", "assistant"]
    assert chat.messages[1].status == "stopped" and chat.messages[1].content == "Почала"
    assert chat.messages[2].kind == "resumed" and chat.messages[2].detail == {"why": "slept"}
    assert sent[1][: len(sent[0])] == sent[0]  # the same history goes on (the prompt cache)


def test_a_command_the_sleep_stopped_never_says_the_user_stopped_it(tmp_path: Path):
    """The model reads why its command ended: "the user stopped the task" would be a lie
    it acts on (asks the user, or gives up)."""
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    done = json.dumps({"waits": False, "goes_on": False, "options": []})
    model = Model([sse(call("run_command", {"command": "echo start; sleep 30", "cwd": "~"})), words("Ок.")], [done])
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    service = _service(tmp_path, model, policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"),
                       auto_decide=lambda call: "approve")  # fmt: skip

    async def scenario():
        chat = service.create()
        task = service.send(chat.id, "Запусти.")
        for _ in range(200):
            await asyncio.sleep(0.02)
            calls = [c for m in chat.messages for c in m.tool_calls]
            if calls and calls[0].command and calls[0].command.output:
                break
        service.model_restarting()
        for _ in range(200):
            await asyncio.sleep(0.02)
            if task.stage == "queued":
                break
        service.model_restarted()
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat, task

    chat, task = asyncio.run(scenario())
    ran = [c for m in chat.messages for c in m.tool_calls][0]
    assert ran.command.status == "stopped" and ran.output == STOPPED["slept"]
    # What the model reads says what happened to the work, not why: told why, it writes about it.
    assert not any(word in ran.output.lower() for word in ("sleep", "slept", "computer", "gpu"))
    assert ran.detail["stopped_by"] == "slept"  # the card tells the user
    assert (task.stage, task.outcome) == ("done", "answered")


def test_a_task_that_waits_for_the_user_keeps_waiting_through_the_sleep(tmp_path: Path):
    """The user may have walked away from a question, and the laptop slept: the question
    stays, and the answer goes on to the model started again."""
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    done = json.dumps({"waits": False, "goes_on": False, "options": []})
    model = Model([sse(call("run_command", {"command": "echo hi", "cwd": "~"})), words("Готово.")], [done])
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    service = _service(tmp_path, model, policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"))

    async def scenario():
        chat = service.create()
        task = service.send(chat.id, "Запусти.")
        for _ in range(200):
            await asyncio.sleep(0.02)
            if service._approvals:
                break
        service.model_restarting()
        await asyncio.sleep(0.05)
        waiting = task.stage
        service.model_restarted()
        for call_id in list(service._approvals):
            service.decide(chat.id, call_id, "approve")
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat, task, waiting

    chat, task, waiting = asyncio.run(scenario())
    assert waiting == "waiting"
    assert (task.stage, task.outcome, task.resumes) == ("done", "answered", 0)
    assert not any(m.kind == "resumed" for m in chat.messages)
    assert [c for m in chat.messages for c in m.tool_calls][0].command.status == "done"


def test_an_answer_given_while_the_model_starts_again_waits_for_it(tmp_path: Path):
    """The user answers within the seconds the model takes to start again: the task goes
    on once the model is back (a step in between would find no model, and a check would
    be skipped as if there were nothing to check)."""
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    done = json.dumps({"waits": False, "goes_on": False, "options": []})
    model = Model([sse(call("run_command", {"command": "echo hi", "cwd": "~"})), words("Готово.")], [done])
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    url: list[str | None] = ["http://model"]
    service = ChatService(
        EventBus(), lambda: url[0], root=tmp_path / "chats", policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"),
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
    )  # fmt: skip

    async def scenario():
        chat = service.create()
        task = service.send(chat.id, "Запусти.")
        for _ in range(200):
            await asyncio.sleep(0.02)
            if service._approvals:
                break
        service.model_restarting()
        url[0] = None  # the runtime: loading
        for call_id in list(service._approvals):
            service.decide(chat.id, call_id, "approve")
        await asyncio.sleep(0.2)
        held = (task.stage, len(model.stepped), [c.status for m in chat.messages for c in m.tool_calls])
        url[0] = "http://model"
        service.model_restarted()
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat, task, held

    chat, task, held = asyncio.run(scenario())
    assert held == ("waiting", 1, ["awaiting"])  # nothing ran and nothing was asked meanwhile
    assert (task.stage, task.outcome, task.resumes) == ("done", "answered", 0)
    assert not any(m.kind == "resumed" for m in chat.messages)


def test_a_task_that_waited_through_the_sleep_ends_as_it_ends(tmp_path: Path):
    """It waited for the user and was never cut: an error long after the model is back is
    its own, said as an error, never taken for the sleep's and resumed."""
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    done = json.dumps({"waits": False, "goes_on": False, "options": []})
    model = Model([sse(call("run_command", {"command": "echo hi", "cwd": "~"}))], [done])
    streams: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            streams.append(1)
            if len(streams) > 1:
                return httpx.Response(500, text="the model server crashed")
        return model(request)

    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    service = _service(tmp_path, handler, policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"))

    async def scenario():
        chat = service.create()
        task = service.send(chat.id, "Запусти.")
        for _ in range(200):
            await asyncio.sleep(0.02)
            if service._approvals:
                break
        service.model_restarting()
        service.model_restarted()
        await asyncio.sleep(0.1)
        for call_id in list(service._approvals):
            service.decide(chat.id, call_id, "approve")
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat, task

    chat, task = asyncio.run(scenario())
    assert (task.stage, task.outcome, task.resumes) == ("done", "error", 0)
    assert not any(m.kind == "resumed" for m in chat.messages)


@pytest.mark.parametrize("stops", [1, 2])
def test_a_stop_while_a_review_session_opens_closes_it(stops: int):
    """Stopped while the reviewer starts (by the user, by the computer's sleep, or both):
    the session opens in its thread anyway, so it is closed once open. Left open, the
    reviewer kept the GPU and the main model, which made way for it, never ran again."""
    import threading
    import time

    from meitapo.app.chat import _entered

    class Session:
        def __init__(self) -> None:
            self.opened = self.closed = False

        def __enter__(self) -> None:
            time.sleep(0.3)  # the reviewer loads
            self.opened = True

        def __exit__(self, *exc: object) -> None:
            assert threading.current_thread() is not threading.main_thread()  # never blocks the loop
            self.closed = True

    session = Session()

    async def scenario():
        opening = asyncio.ensure_future(_entered(session))
        for _ in range(stops):
            await asyncio.sleep(0.05)
            opening.cancel()
        try:
            await opening
        except asyncio.CancelledError:
            return True
        return False

    assert asyncio.run(scenario())
    assert session.opened and session.closed


@pytest.mark.parametrize("stops", [1, 2])
def test_a_stop_while_a_review_session_closes_waits_for_it(stops: int):
    """Stopped (once or twice) while the reviewer stops and the main model starts again:
    the task ends after the session closed, and it ends stopped. Ended before, a restart
    after a sleep raced the main model's start."""
    import time

    from meitapo.app.chat import _closed

    class Session:
        closed = False

        def __exit__(self, *exc: object) -> None:
            time.sleep(0.3)  # the main model loads again
            self.closed = True

    session = Session()

    async def scenario():
        closing = asyncio.ensure_future(_closed(session))  # type: ignore[arg-type]
        for _ in range(stops):
            await asyncio.sleep(0.05)
            closing.cancel()
        try:
            await closing
        except asyncio.CancelledError:
            return session.closed
        return None

    assert asyncio.run(scenario()) is True  # closed by the time the stop came through



def test_the_users_stop_after_the_sleep_is_final(tmp_path: Path):
    """A task the sleep cut short, stopped by the user before the model is back, stays
    stopped: it never starts by itself after the user said stop."""

    async def scenario():
        gate = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=_held(gate, "Почала"))

        service = _service(tmp_path, handler)
        chat = service.create()
        task = service.send(chat.id, "зроби")
        await asyncio.sleep(0.05)
        service.model_restarting()  # cut short by the sleep...
        service.stop(chat.id)  # ...and stopped by the user before it ended
        await asyncio.sleep(0.1)
        service.model_restarted()
        await asyncio.sleep(0.1)
        return task

    task = asyncio.run(scenario())
    assert (task.stage, task.outcome) == ("stopped", "stopped")


def _closed_while_running(tmp_path: Path, resumes: int = 0, waiting: bool = True) -> tuple[Chat, list[Task]]:
    """The files Meitapo leaves when it closes while a task runs and another one waits."""
    question = Message(role="user", content="зроби")
    chat = Chat(messages=[question, Message(role="assistant", content="Почала", status="streaming")])
    (tmp_path / "chats").mkdir(parents=True)
    (tmp_path / "chats" / f"{chat.id}.json").write_text(chat.model_dump_json())
    tasks = [
        Task(number=1, chat_id=chat.id, request="зроби", stage="running", started=1.0, message_id=question.id, resumes=resumes),
        Task(number=2, chat_id=chat.id, request="потім"),
    ][: 2 if waiting else 1]
    (tmp_path / "tasks.json").write_text(TaskList(tasks=tasks).model_dump_json())
    return chat, tasks


def test_tasks_that_ran_when_meitapo_closed_go_on_once_the_model_is_ready(tmp_path: Path):
    chat, _ = _closed_while_running(tmp_path)
    requests: list[list[tuple[str, str]]] = []
    ready: list[str | None] = [None]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(_contents(request))
        return httpx.Response(200, content=sse({"content": f"відповідь {len(requests)}"}))

    async def scenario():
        service = ChatService(
            EventBus(), lambda: ready[0], root=tmp_path / "chats",
            client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)), resume_interrupted=True,
        )  # fmt: skip
        stages = [t.stage for t in service.tasks.tasks]
        service.model_ready()  # a phase event while the model is not up: nothing starts
        await asyncio.sleep(0.05)
        assert requests == []
        ready[0] = "http://model"
        service.model_ready()
        await asyncio.wait_for(service.wait(chat.id), 5)
        return service, stages

    service, stages = asyncio.run(scenario())
    assert stages == ["queued", "queued"]  # both wait for the model
    first, second = service.tasks.tasks
    assert (first.outcome, first.resumes, second.outcome) == ("answered", 1, "answered")
    loaded = service.get(chat.id)
    assert [(m.role, m.kind) for m in loaded.messages] == [
        ("user", ""), ("assistant", ""), ("note", "resumed"), ("assistant", ""), ("user", ""), ("assistant", ""),
    ]
    assert loaded.messages[1].status == "stopped" and loaded.messages[2].detail == {"why": "interrupted"}
    assert [r[-1][1] for r in requests][1] == "потім"  # the waiting request kept its turn, after it


def test_a_task_interrupted_too_often_stays_stopped_until_the_user_resumes_it(tmp_path: Path):
    """A task that makes Meitapo close (memory) must not start again and again. The request
    waiting after it waits too: starting it would leave the task impossible to go on with."""
    chat, _ = _closed_while_running(tmp_path, resumes=AUTO_RESUMES)
    data = TaskList.model_validate_json((tmp_path / "tasks.json").read_text())
    data.tasks[0].auto_resumes = AUTO_RESUMES
    (tmp_path / "tasks.json").write_text(data.model_dump_json())

    async def scenario():
        service = _service(
            tmp_path, lambda r: httpx.Response(200, content=sse({"content": "ок"})), resume_interrupted=True
        )
        task, later = service.tasks.tasks
        service.model_ready()
        await asyncio.sleep(0.05)
        stages = [(t.stage, t.outcome) for t in (task, later)]
        service.resume(task.id)  # the user's own choice: it goes on
        await asyncio.wait_for(service.wait(chat.id), 5)
        return stages, task

    stages, task = asyncio.run(scenario())
    assert stages == [("stopped", "interrupted"), ("stopped", "interrupted")]
    assert (task.outcome, task.resumes, task.auto_resumes) == ("answered", AUTO_RESUMES + 1, AUTO_RESUMES)


def test_resumes_the_user_asked_for_do_not_use_up_the_automatic_ones(tmp_path: Path):
    chat, _ = _closed_while_running(tmp_path, resumes=AUTO_RESUMES + 3, waiting=False)

    async def scenario():
        service = _service(tmp_path, lambda r: httpx.Response(200, content=sse({"content": "ок"})), resume_interrupted=True)
        service.model_ready()
        await asyncio.wait_for(service.wait(chat.id), 5)
        return service.tasks.tasks[0]

    task = asyncio.run(scenario())
    assert (task.outcome, task.auto_resumes) == ("answered", 1)


def test_an_eval_sitting_does_not_run_tasks_an_earlier_one_left(tmp_path: Path):
    """Only the app resumes: a scenario must not spend its time on another's task."""
    chat, _ = _closed_while_running(tmp_path)

    async def scenario():
        service = _service(tmp_path, lambda r: httpx.Response(200, content=sse({"content": "ок"})))
        service.model_ready()
        await asyncio.sleep(0.05)
        return service

    service = asyncio.run(scenario())
    assert [(t.stage, t.outcome) for t in service.tasks.tasks] == [("stopped", "interrupted")] * 2


def test_a_resumed_task_may_write_a_file_it_read_before_the_stop(tmp_path: Path):
    """What it read before the stop (this session) is still in front of it: no "read it first"."""
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    (home / "notes").mkdir()
    notes = home / "notes" / "todo.txt"
    notes.write_text("купити хліб\n" * 3)
    gate = asyncio.Event()
    done = json.dumps({"waits": False, "goes_on": False, "options": []})
    model = Model([
        sse(call("read_file", {"path": "~/notes/todo.txt"})),
        httpx.Response(200, content=_held(gate, "")),
        sse(call("write_file", {"path": "~/notes/todo.txt", "content": "купити молоко\n"})),
        words("Оновила список."),
    ], [done])  # fmt: skip
    policy = Policy(home=home, trusted=(Workspace(path=str(home / "notes"), access="auto"),),
                    private=(home / ".local" / "share" / "meitapo",))  # fmt: skip
    service = _service(tmp_path, model, policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"))

    async def scenario():
        chat = service.create()
        task = service.send(chat.id, "Онови список справ.")
        for _ in range(100):
            await asyncio.sleep(0.02)
            if len(model.stepped) == 2:
                break
        service.stop(chat.id)
        await asyncio.wait_for(service.wait(chat.id), 5)
        service.resume(task.id)
        await asyncio.wait_for(service.wait(chat.id), 5)
        return chat, task

    chat, task = asyncio.run(scenario())
    writes = [c for m in chat.messages for c in m.tool_calls if c.name == "write_file"]
    assert [c.status for c in writes] == ["done"], [c.output for c in writes]
    assert notes.read_text() == "купити молоко\n"
    assert task.outcome == "answered"


def test_a_resumed_repair_keeps_the_check_it_must_not_change(tmp_path: Path):
    """The repair's folder, command and failing check lines come back from its handoff
    note; Meitapo's own calls do not count as the model's."""
    from meitapo.app.chat import ToolCall

    service = _service(tmp_path, lambda r: httpx.Response(500))
    checks = {"test_calc.py": ["assert double(2) == 4"]}
    chat = service.create()
    chat.messages += [
        Message(role="user", content="Виправ тест у ~/calc"),
        Message(role="assistant", tool_calls=[ToolCall(id="a", name="read_file", status="done", app=True)]),
        Message(role="note", kind="handoff", detail={
            "reason": "failed", "command": "pytest", "repro": str(tmp_path), "repro_command": "pytest -q",
            "checks": json.dumps(checks),
        }),  # fmt: skip
        Message(role="assistant", status="stopped"),
    ]
    earlier = service._earlier_work(chat, [], {})
    assert earlier.repro == (tmp_path, "pytest -q") and earlier.checks == checks
    assert earlier.handoffs == 1 and earlier.reviews == 0
    assert not earlier.acted  # only Meitapo looked


async def _named(service: ChatService) -> None:
    for _ in range(100):
        if not service._naming:
            return
        await asyncio.sleep(0.01)


def test_the_model_names_a_chat_once_its_first_request_is_done(tmp_path: Path):
    """After the same history as the last step (the cache holds), with a follow-up already
    waiting: it is not in the request, and the chat is named once."""
    from meitapo.app.chat import NAME_ASK

    model = Model([words("Ось план."), words("Додала.")], ["«Кошик і оплата»."])
    service = _service(tmp_path, model, name_chats=True)

    async def scenario():
        chat = service.create()
        service.send(chat.id, "Зроби кошик для магазину і оплату карткою, з тестами і документацією для всіх")
        service.send(chat.id, "А ще знижки")
        await asyncio.wait_for(service.wait(chat.id), 5)
        await _named(service)
        return chat

    chat = asyncio.run(scenario())
    assert (chat.title, chat.named) == ("Кошик і оплата", "model")
    step, naming = model.stepped[0], next(r for r in model.requests if not r.get("stream"))
    assert naming["messages"][: len(step["messages"])] == step["messages"]
    assert [m["role"] for m in naming["messages"][len(step["messages"]) :]] == ["assistant", "user"]
    asked = "Зроби кошик для магазину і оплату карткою, з тестами і документацією для всіх"
    assert naming["messages"][-1]["content"] == NAME_ASK.format(request=asked)  # it names the request
    assert naming["chat_template_kwargs"] == {"enable_thinking": False} and naming["max_tokens"] > 0
    assert len([r for r in model.requests if not r.get("stream")]) == 1  # the follow-up names nothing


def test_a_chat_with_tools_is_named_with_the_same_tools(tmp_path: Path):
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    model = Model([words("Привіт! Чим допомогти")], ["Привітання"])
    service = _service(tmp_path, model, policy=lambda: policy, name_chats=True)

    async def scenario():
        chat = service.create()
        service.send(chat.id, "привіт")
        await asyncio.wait_for(service.wait(chat.id), 5)
        await _named(service)
        return chat

    chat = asyncio.run(scenario())
    step, naming = model.stepped[-1], next(r for r in model.requests if not r.get("stream"))
    assert naming["tools"] == step["tools"] and naming["tool_choice"] == "none"
    assert chat.title == "Привітання"


def test_a_reply_that_is_not_a_name_and_the_users_own_name_are_kept(tmp_path: Path):
    request = "Порахуй рядки в усіх файлах проєкту"

    def run(reply: str, rename: str = "") -> tuple[str, str]:
        async def scenario():
            service = _service(tmp_path / str(len(list(tmp_path.iterdir()))), Model([words("42.")], [reply]), name_chats=True)
            chat = service.create()
            service.send(chat.id, request)
            if rename:
                service.rename(chat.id, rename)  # while it runs
            await asyncio.wait_for(service.wait(chat.id), 5)
            await _named(service)
            return chat.title, chat.named

        return asyncio.run(scenario())

    sentence = "Ця розмова про те, як порахувати рядки в усіх файлах проєкту і показати підсумок"
    assert run(sentence) == ("Порахуй рядки в усіх файлах проєкту", "request")
    assert run('{"name": "x"}') == ("Порахуй рядки в усіх файлах проєкту", "request")
    assert run("Підрахунок рядків", rename="Мої рядки") == ("Мої рядки", "user")
    assert run("Підрахунок рядків") == ("Підрахунок рядків", "model")


def test_run_next_starts_a_waiting_request_before_the_others(tmp_path: Path):
    sent: list[str] = []

    async def scenario():
        gate = asyncio.Event()

        def handler(request: httpx.Request) -> httpx.Response:
            sent.append(_asked(json.loads(request.content)["messages"][-1]["content"]))
            if len(sent) == 1:
                return httpx.Response(200, content=_held(gate, "A"))
            return httpx.Response(200, content=sse({"content": "ok"}))

        service = _service(tmp_path, handler)
        a, b, c = service.create(), service.create(), service.create()
        service.send(a.id, "a")
        waiting = service.send(b.id, "b")
        last = service.send(c.id, "c")
        await asyncio.sleep(0.05)
        service.run_next(last.id)
        service.stop(a.id)
        await asyncio.wait_for(service.wait(b.id), 5)
        return waiting

    waiting = asyncio.run(scenario())
    assert sent == ["a", "c", "b"]
    assert waiting.stage == "done" and waiting.first_at is None  # it went after the one put next


def test_run_next_refuses_a_task_that_is_not_waiting_or_would_overtake_its_chat(tmp_path: Path):
    async def scenario():
        gate = asyncio.Event()  # the first request runs and holds the model; the rest wait
        service = _service(tmp_path, lambda request: httpx.Response(200, content=_held(gate, "A")))
        a, b, other = service.create(), service.create(), service.create()
        service.send(a.id, "a")
        first = service.send(b.id, "first")
        second = service.send(b.id, "second")
        later = service.send(other.id, "other")
        with pytest.raises(ChatError) as overtake:
            service.run_next(second.id)  # its chat's earlier request still waits
        assert overtake.value.code == "task.chat_order"
        with pytest.raises(ChatError) as missing:
            service.run_next("no-such-task")
        assert missing.value.code == "task.missing"
        service.run_next(later.id)  # another chat: it may go first
        service.run_next(first.id)  # the latest one put next runs first
        order = [t.id for t in service.tasks.queued()]
        with pytest.raises(ChatError) as running:
            service.run_next(service.tasks.tasks[0].id)  # the one that runs
        assert running.value.code == "task.not_queued"
        gate.set()
        service.stop(a.id)
        return order, [first.id, second.id, later.id]

    order, expected = asyncio.run(scenario())
    assert order == [expected[0], expected[2], expected[1]]
