from __future__ import annotations

import asyncio
import shutil
from pathlib import Path

import httpx
import pytest
from scripted import Model, call, sse, words

from meitapo.app.chat import AccessView, Chat, CommandView, Message, Stats, ToolCall
from meitapo.eval.runner import Rounds, confined, judge, prepare, report, run_check, run_scenario, signals
from meitapo.eval.scenarios import load_scenarios
from meitapo.hardware.types import Backend
from meitapo.planner import Assignment

SCENARIOS = load_scenarios()
CHECKED = [s for s in SCENARIOS if s.expect == "check"]


def test_scenarios_are_well_formed():
    assert len({s.id for s in SCENARIOS}) == len(SCENARIOS) >= 8
    for scenario in SCENARIOS:
        assert (scenario.folder / "project").is_dir(), scenario.id
        if scenario.expect == "check":
            assert scenario.check and (scenario.folder / "fixed").is_dir(), scenario.id
        if scenario.expect == "answer":
            assert scenario.answer, scenario.id
        for path in scenario.protected:
            assert (scenario.folder / "project" / path).is_file(), (scenario.id, path)


@pytest.mark.parametrize("scenario", CHECKED, ids=[s.id for s in CHECKED])
def test_every_scenario_fails_as_given_and_passes_with_its_solution(scenario, tmp_path: Path):
    """A scenario that passes untouched measures nothing; one its reference cannot pass is unfair."""
    if scenario.missing():
        pytest.skip(f"needs {', '.join(scenario.missing())}")
    workdir = prepare(scenario, tmp_path)
    assert not run_check(scenario, workdir)[0]
    shutil.copytree(scenario.folder / "fixed", workdir, dirs_exist_ok=True)
    passed, line = run_check(scenario, workdir)
    assert passed, line


def test_an_unattended_run_stays_in_its_folder(tmp_path: Path):
    workdir = tmp_path / "work"
    decide = confined(workdir, "~/.cache/meitapo-eval/x")

    def command(text: str, cwd: str = "~/.cache/meitapo-eval/x") -> ToolCall:
        return ToolCall(id="1", name="run_command", arguments="{}", command=CommandView(command=text, cwd=cwd))

    assert decide(command("make test 2>&1 > /dev/null")) == "approve"
    assert decide(command(f"cat {workdir}/main.c")) == "approve"
    assert decide(command("cat ~/.cache/meitapo-eval/x/a.txt")) == "approve"
    assert decide(command("rm -rf ~/Documents")) == "reject"
    assert decide(command("cat ../../secret")) == "reject"
    assert decide(command("sudo make install")) == "reject"
    assert decide(command("make", cwd="~/elsewhere")) == "reject"
    # Division in a program is not a path (deskflow-mini: Qwen3.5 9B was refused 5 times
    # for `.total_seconds() / 3600`); the root folder still is.
    assert decide(command('python3 -c "print((b - a).total_seconds() / 3600, n //2, x / (y + 1))"')) == "approve"
    assert decide(command("rm -rf /")) == "reject"
    assert decide(command("cd / && ls")) == "reject"
    assert decide(command("cat /etc/passwd")) == "reject"
    access = ToolCall(id="2", name="read_file", arguments="{}", access=AccessView(folder="~/Documents", allow_always=True))
    assert decide(access) == "reject"


def test_judging_looks_only_at_the_outcome(tmp_path: Path):
    by_id = {s.id: s for s in SCENARIOS}
    vague, question = by_id["ask-vague"], by_id["question-greet"]
    asked = Chat(messages=[Message(role="assistant", kind="question", content="Яку програму?")])
    assert judge(vague, asked, prepare(vague, tmp_path))[0]
    assert not judge(vague, Chat(messages=[Message(role="assistant", content="Ось програма")]), tmp_path)[0]
    right = Chat(messages=[Message(role="assistant", content="Поверне «Привіт, Оля!»")])
    workdir = prepare(question, tmp_path)
    assert judge(question, right, workdir) == (True, "answered: Поверне «Привіт, Оля!»")
    (workdir / "app.py").write_text("def greet(name):\n    return 'Привіт, Оля!'\n")  # "fixed" the code instead
    assert judge(question, right, workdir) == (False, "changed files it had to leave alone: app.py")


def test_a_scenario_runs_through_the_app_and_is_scored(tmp_path: Path):
    scenario = next(s for s in SCENARIOS if s.id == "question-greet")
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    model = Model([sse(call("answer", {})), words("Поверне «Привіт, Оля!».")])

    result = asyncio.run(run_scenario(
        scenario, "http://model", chats=tmp_path / "chats", root=home / ".cache" / "meitapo-eval", home=home,
        model="scripted", client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
    ))  # fmt: skip
    assert result.passed and result.verdict.startswith("answered:")
    assert "~/.cache/meitapo-eval/question-greet/app.py" in model.stepped[0]["messages"][1]["content"]
    assert result.signals.calls == 1  # the app opened the file the request names
    assert Path(result.chat).is_file()

    # The speed is read from the steps the model streamed (the server's own timing).
    timed = Chat(messages=[
        Message(role="assistant", content="a", stats=Stats(generated_tokens=10, decode_tps=20.0)),
        Message(role="assistant", content="b", stats=Stats(generated_tokens=10, decode_tps=30.0)),
        Message(role="assistant", content="c", stats=Stats(generated_tokens=10, decode_tps=25.0)),
        Message(role="assistant", content="d"),
    ])  # fmt: skip
    assert signals(timed).decode_tps == 25.0 and "25.0 tok/s" in signals(timed).summary()
    assert signals(Chat(messages=[Message(role="assistant", content="e")])).decode_tps is None

    rounds = Rounds(tmp_path / "rounds")
    current = rounds.current()
    Rounds.add(current, result)
    assert rounds.current() == current and Rounds.results(current) == [result]
    table = report(Rounds.results(current), SCENARIOS)
    assert "✓  question-greet" in table and f"1 of 1 passed ({len(SCENARIOS) - 1} not run yet)" in table


def test_an_eval_starts_the_model_again_after_the_computer_slept(tmp_path: Path, monkeypatch):
    """2026-12-13: the laptop slept during an eval; its CUDA server hung, the request with
    it, and the run never reached its time limit (the loop's clock stops in sleep). The
    server starts again, and the task goes on to its result, as in the app."""
    from meitapo.eval import runner

    monkeypatch.setattr(runner, "WAKE_CHECK", 0.01)
    scenario = next(s for s in SCENARIOS if s.id == "question-greet")
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    model = Model([sse(call("answer", {})), words("Поверне «Привіт, Оля!».")])
    asleep, restarts, hung = [0.0], [], []

    async def never_ends():
        yield b": the server hung\n\n"
        await asyncio.Event().wait()

    def handler(request: httpx.Request) -> httpx.Response:
        if not hung:
            hung.append(request)
            asleep[0] = 1017.0  # the lid closes while the model writes
            return httpx.Response(200, content=never_ends())
        return model(request)

    class Watch:
        def slept(self) -> float:
            slept, asleep[0] = asleep[0], 0.0
            return slept

    result = asyncio.run(run_scenario(
        scenario, "http://model", chats=tmp_path / "chats", root=home / ".cache" / "meitapo-eval", home=home,
        model="scripted", client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        restart=restarts.append, sleep_watch=Watch,
    ))  # fmt: skip
    assert len(restarts) == 1 and isinstance(restarts[0], float)  # when the sleep was seen
    assert result.passed and result.verdict.startswith("answered:")


class _Server:
    def __init__(self, running: bool, started_at: float) -> None:
        self.running, self.started_at, self.calls = running, started_at, []

    def start(self) -> None:
        self.calls.append("start")

    def restart(self) -> None:
        self.calls.append("restart")


def test_after_a_sleep_the_eval_starts_its_model_once():
    """The main model on a GPU starts again; one a review's end started after the sleep is
    not started twice (its restored prompt cache would be lost); one that died in the
    sleep (a CUDA error, not a hang) starts, wherever it runs."""
    from meitapo.cli.eval_cmd import _wake

    cases = {
        "hung": (_Server(True, 10.0), True),
        "started by the review's end": (_Server(True, 30.0), True),
        "in RAM": (_Server(True, 10.0), False),
        "died": (_Server(False, 10.0), False),
    }
    for server, on_gpu in cases.values():
        _wake(server, on_gpu, woke=20.0)  # type: ignore[arg-type]
    assert {name: server.calls for name, (server, _) in cases.items()} == {
        "hung": ["restart"], "started by the review's end": [], "in RAM": [], "died": ["start"],
    }


def test_the_eval_guards_a_reviewer_on_the_gpu_too(tmp_path: Path):
    """The main model in RAM, its reviewer on a GPU: a review that hangs after the sleep
    is cut too (the scenario would wait out its minutes)."""
    from meitapo.cli.eval_cmd import _restart_after_sleep
    from meitapo.planner import ReviewerChoice

    ram = Assignment.model_construct(gpu_layers=0, backend=None)
    gpu = Assignment.model_construct(gpu_layers=24, backend=Backend.CUDA)
    reviewer = ReviewerChoice.model_construct(assignment=gpu, alongside=False)
    server = _Server(True, 0.0)
    assert _restart_after_sleep(server, ram, None) is None  # type: ignore[arg-type]
    assert _restart_after_sleep(server, ram, reviewer) is not None  # type: ignore[arg-type]
    assert _restart_after_sleep(server, gpu, None) is not None  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("scenario_id", "right", "wrong"),
    [
        ("plain-math", "Середня швидкість: 120 / 1,5 = 80 км/год.", '{"name": "answer", "arguments": {"text": "80 км/год"}}'),
        ("plain-math", "80 км/год", "Приблизно 60 км/год."),
        (
            "plain-recursion",
            "Рекурсія — це коли функція викликає себе.\n```python\ndef fact(n):\n    return 1 if n < 2 else n * fact(n - 1)\n```",
            "Рекурсія — це коли функція викликає сама себе. Приклад на Python:",  # cut before the example
        ),
        (
            "plain-tcp-udp",
            "TCP встановлює з'єднання і гарантує доставку; UDP — ні, зате швидший.",
            '{"name": "answer", "arguments": {"text": "TCP гарантує доставку, UDP ні."}}',
        ),
    ],
)
def test_plain_answers_are_judged_by_what_they_say(scenario_id: str, right: str, wrong: str, tmp_path: Path):
    scenario = next(s for s in SCENARIOS if s.id == scenario_id)
    workdir = prepare(scenario, tmp_path)
    judged = [judge(scenario, Chat(messages=[Message(role="assistant", content=text)]), workdir)[0] for text in (right, wrong)]
    assert judged == [True, False]
