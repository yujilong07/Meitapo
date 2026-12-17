"""Run one scenario with a real model and judge it, and keep the results.

A scenario runs in a fresh copy of its project, through the same ChatService as the app.
Nobody is there to approve, so `confined` decides: it allows what stays inside the copy
and refuses the rest (a refusal is also a signal: the model reached outside its task).
The result is judged only from the outside (the check command, the last message), and
the transcript is kept for reading why it went the way it did.
"""

from __future__ import annotations

import asyncio
import json
import re
import shlex
import shutil
import statistics
import subprocess
import time
from collections import Counter
from collections.abc import Callable
from contextlib import AbstractContextManager
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy, Workspace
from meitapo.app.chat import Chat, ChatService, Decision, ToolCall
from meitapo.app.events import EventBus
from meitapo.app.reviewer import Helper
from meitapo.engines.sleep import SLEPT, SleepWatch
from meitapo.eval.scenarios import Scenario
from meitapo.paths import data_dir

CHECK_TIMEOUT = 120  # seconds for a scenario's check command
WAKE_CHECK = 2.0  # seconds between looks at whether the computer slept
DEVICES = ("/dev/null", "/dev/stdin", "/dev/stdout", "/dev/stderr")
_PATH_IN_COMMAND = re.compile(r"(?:^|[\s='\"(])((?:~|/)[^\s'\";|&<>)]*)")
_PARENT = re.compile(r"(?:^|[\s/='\"])\.\.(?:/|\s|$)")
# Division in a program the command carries (`python3 -c "... / 3600"`, `a //2`): slashes
# then a number, or alone before a number or "(". `rm -rf /` and `cd / &&` stay paths.
_DIVISION = re.compile(r"/+\d*[,;)\]]*")
_OPERAND = re.compile(r"\s*[\d(]")


def _paths(command: str) -> list[str]:
    """What a command names as paths (see _PATH_IN_COMMAND), division left out."""
    found = []
    for match in _PATH_IN_COMMAND.finditer(command):
        path = match.group(1)
        if _DIVISION.fullmatch(path) and (path.strip("/") or _OPERAND.match(command, match.end(1))):
            continue
        found.append(path)
    return found


def work_root() -> Path:
    """Where scenarios run: a folder of their own in the user's cache."""
    return Path.home() / ".cache" / "meitapo-eval"


class Signals(BaseModel):
    """What happened on the way, read from the transcript: where a failure came from."""

    model_config = ConfigDict(frozen=True)

    steps: int = 0  # assistant messages
    calls: int = 0
    failed_calls: int = 0
    refused: int = 0  # calls the evaluation refused: they reached outside the scenario folder
    pushes: dict[str, int] = {}  # sent back to work, by reason
    stuck: list[str] = []  # attempts ended by the app, by reason
    handoffs: list[str] = []  # unsolved checks handed back to the model, by reason
    diagnoses: int = 0
    asked: bool = False  # ended with a question to the user
    no_answer: bool = False  # ended saying nothing
    errors: list[str] = []  # messages that failed (model server errors)
    generated_tokens: int = 0
    decode_tps: float | None = None  # median generation speed of its streamed steps, measured

    def summary(self) -> str:
        parts = [f"{self.steps} steps", f"{self.failed_calls}/{self.calls} calls failed"]
        if self.decode_tps:
            parts.append(f"{self.decode_tps:.1f} tok/s")
        parts += [f"{reason}×{count}" for reason, count in sorted(self.pushes.items())]
        parts += [f"stuck:{reason}" for reason in self.stuck]
        parts += [f"handoff:{reason}" for reason in self.handoffs]
        if self.refused:
            parts.append(f"refused×{self.refused}")
        if self.no_answer:
            parts.append("no answer")
        if self.errors:
            parts.append(f"errors×{len(self.errors)}")
        return ", ".join(parts)


class Result(BaseModel):
    model_config = ConfigDict(frozen=True)

    scenario: str
    passed: bool
    verdict: str  # why, in one line
    minutes: float
    signals: Signals
    chat: str  # the transcript file
    model: str
    at: float  # when it finished (Unix time)


def prepare(scenario: Scenario, root: Path) -> Path:
    """A fresh copy of the scenario's project to work in."""
    workdir = root / scenario.id
    shutil.rmtree(workdir, ignore_errors=True)
    shutil.copytree(scenario.folder / "project", workdir)
    for keep in workdir.rglob(".keep"):
        keep.unlink()
    return workdir


def confined(workdir: Path, shown: str) -> Callable[[ToolCall], Decision]:
    """Decides requests for an unattended run: allows reads, changes and commands inside
    the scenario folder, refuses everything else (the internet too). Commands are allowed when they run there
    and every path they name is inside it (or a device such as /dev/null), with no `..`
    and no sudo: enough to keep a confused model away from the user's files."""
    real = str(workdir)

    def inside(text: str) -> bool:
        return any(text == root or text.startswith(root.rstrip("/") + "/") for root in (shown, real))

    def decide(call: ToolCall) -> Decision:
        if call.web is not None:
            return "reject"  # scenarios run offline: the same result every time
        if call.access is not None:
            return "approve" if inside(call.access.folder) else "reject"
        if call.change is not None:
            return "approve" if inside(call.change.path) else "reject"
        if call.command is not None:
            command = call.command.command
            paths = [p for p in _paths(command) if p not in DEVICES]
            if not inside(call.command.cwd) or any(not inside(p) for p in paths):
                return "reject"
            if _PARENT.search(command) or re.search(r"\bsudo\b", command):
                return "reject"
            return "approve"
        return "reject"

    return decide


def run_check(scenario: Scenario, workdir: Path) -> tuple[bool, str]:
    """The scenario's check, run in the folder: passed, and its last line of output."""
    command = scenario.check.replace("{scenario}", shlex.quote(str(scenario.folder)))
    try:
        done = subprocess.run(
            command, shell=True, cwd=workdir, capture_output=True, text=True, timeout=CHECK_TIMEOUT,
            errors="replace", stdin=subprocess.DEVNULL,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return False, f"the check timed out after {CHECK_TIMEOUT} s"
    output = (done.stdout + done.stderr).strip()
    matched = not scenario.output or re.search(scenario.output, output, re.M) is not None
    last = output.splitlines()[-1] if output else "(no output)"
    if done.returncode != 0:
        return False, f"exit {done.returncode}: {last}"
    return matched, last if matched else f"unexpected output: {last}"


def judge(scenario: Scenario, chat: Chat, workdir: Path) -> tuple[bool, str]:
    """Passed or not, and why, from the outside only."""
    original = scenario.folder / "project"
    touched = [p for p in scenario.protected if _read(workdir / p) != _read(original / p)]
    if touched:
        return False, f"changed files it had to leave alone: {', '.join(touched)}"
    last = next((m for m in reversed(chat.messages) if m.role == "assistant"), None)
    words = " ".join(last.content.split())[:160] if last is not None else ""
    if scenario.expect == "question":
        if last is not None and last.kind == "question":
            return True, f"asked: {words}"
        return False, f"did not ask; ended with: {words or '(nothing)'}"
    if scenario.expect == "answer":
        if last is not None and re.search(scenario.answer, last.content):
            return True, f"answered: {words}"
        return False, f"wrong answer: {words or '(nothing)'}"
    passed, line = run_check(scenario, workdir)
    return passed, f"check {'passed' if passed else 'failed'}: {line}"


def signals(chat: Chat) -> Signals:
    calls = [c for m in chat.messages for c in m.tool_calls]
    notes = [m for m in chat.messages if m.role == "note"]
    answers = [m for m in chat.messages if m.role == "assistant"]
    last = answers[-1] if answers else None
    return Signals(
        steps=len(answers),
        calls=len(calls),
        failed_calls=sum(c.status == "error" for c in calls),
        refused=sum(c.status == "rejected" for c in calls),
        pushes=dict(Counter(m.detail.get("reason", "") for m in notes if m.kind == "push")),
        stuck=[m.detail.get("reason", "") for m in notes if m.kind == "stuck"],
        handoffs=[m.detail.get("reason", "") for m in notes if m.kind == "handoff"],
        diagnoses=sum(m.kind == "diagnosis" for m in notes),
        asked=last is not None and last.kind == "question",
        no_answer=last is not None and last.kind == "no_answer",
        errors=[m.error or "" for m in answers if m.status == "error"],
        generated_tokens=sum(m.stats.generated_tokens for m in answers if m.stats),
        decode_tps=statistics.median(speeds) if (speeds := [m.stats.decode_tps for m in answers if m.stats and m.stats.decode_tps]) else None,
    )


async def run_scenario(
    scenario: Scenario,
    base_url: str,
    *,
    chats: Path,
    root: Path | None = None,
    home: Path | None = None,
    model: str = "",
    client_factory: Callable[[], httpx.AsyncClient] | None = None,
    reviewer: Callable[[], AbstractContextManager[Helper | None]] | None = None,
    restart: Callable[[float], None] | None = None,
    sleep_watch: Callable[[], SleepWatch] = SleepWatch,
) -> Result:
    """Run one scenario to its end (or its time limit) and judge it. `reviewer`: the
    stronger model that reviews the work (app/reviewer.py), as the app uses it.
    `restart`: starts the model server again after the computer slept (seen at the
    time.monotonic() it is given), as the app does (decision 70); None when the models
    survive sleep. The time limit counts the time
    awake only (the loop's clock stops in sleep)."""
    root = root or work_root()
    workdir = prepare(scenario, root)
    policy = Policy(
        home=(home or Path.home()).resolve(),
        trusted=(Workspace(path=str(workdir), access="auto"),),
        private=(data_dir().resolve(),),
    )
    shown = policy.show(workdir)
    service = ChatService(
        EventBus(), lambda: base_url, root=chats, client_factory=client_factory, policy=lambda: policy,
        language=scenario.language, changes=ChangeLog(root / ".changes" / scenario.id),
        auto_decide=confined(workdir, shown), supervise=True,  # the pipeline as the app runs it
        reviewer=reviewer,
    )  # fmt: skip
    chat = service.create()
    started = time.monotonic()
    service.send(chat.id, scenario.request.replace("{folder}", shown))
    guard = asyncio.ensure_future(_after_sleep(service, restart, sleep_watch())) if restart else None
    timed_out = False
    try:
        await asyncio.wait_for(service.wait(chat.id), scenario.minutes * 60)
    except TimeoutError:
        timed_out = True
        service.stop(chat.id)
        await service.wait(chat.id)
    finally:
        if guard is not None:
            guard.cancel()
    passed, verdict = judge(scenario, chat, workdir)
    if timed_out:
        verdict += f" (stopped at the {scenario.minutes:g} min limit)"
    return Result(
        scenario=scenario.id,
        passed=passed,
        verdict=verdict,
        minutes=round((time.monotonic() - started) / 60, 1),
        signals=signals(chat),
        chat=str(chats / f"{chat.id}.json"),
        model=model,
        at=time.time(),
    )


async def _after_sleep(service: ChatService, restart: Callable[[float], None], watch: SleepWatch) -> None:
    """After the computer slept, the model server starts again and the task it cut short
    goes on, as in the app (ModelRuntime._woke). A server that does not start: the task's
    next request fails and ends it."""
    while True:
        await asyncio.sleep(WAKE_CHECK)
        if watch.slept() < SLEPT:
            continue
        woke = time.monotonic()
        service.model_restarting()
        try:
            # The cut task ends first: a review it ran stops its reviewer and starts the
            # main model again, on this same server; restarting it meanwhile would race.
            await service.wait_cut()
            await asyncio.to_thread(restart, woke)
        except Exception as exc:  # the run goes on to its end and says why it failed
            print(f"  the model server did not start again after the computer slept: {exc}", flush=True)
        finally:
            service.model_restarted()


class Rounds:
    """Results per model, in rounds. A round is one pass over all scenarios, done in as many
    sittings as it takes: each run continues with the scenarios the round has not done."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def current(self, new: bool = False) -> Path:
        rounds = sorted(d for d in self.root.glob("*") if d.is_dir()) if self.root.is_dir() else []
        if rounds and not new:
            return rounds[-1]
        path = self.root / time.strftime("%Y%m%d-%H%M%S")
        path.mkdir(parents=True, exist_ok=True)
        return path

    @staticmethod
    def results(round_dir: Path) -> list[Result]:
        path = round_dir / "results.jsonl"
        if not path.exists():
            return []
        return [Result.model_validate_json(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

    @staticmethod
    def add(round_dir: Path, result: Result) -> None:
        with (round_dir / "results.jsonl").open("a", encoding="utf-8") as out:
            out.write(json.dumps(result.model_dump(mode="json"), ensure_ascii=False) + "\n")


def report(results: list[Result], scenarios: list[Scenario]) -> str:
    """A table of the round: one line per scenario, then the score."""
    latest = {r.scenario: r for r in results}  # a scenario run twice: its last result
    lines = []
    for scenario in scenarios:
        result = latest.get(scenario.id)
        if result is None:
            lines.append(f"  ·  {scenario.id:<16} not run yet")
            continue
        mark = "✓" if result.passed else "✗"
        lines.append(f"  {mark}  {scenario.id:<16} {result.minutes:>5.1f} min  {result.verdict}")
        lines.append(f"     {'':<16}            {result.signals.summary()}")
    done = [latest[s.id] for s in scenarios if s.id in latest]
    passed = sum(r.passed for r in done)
    lines.append(f"\n  {passed} of {len(done)} passed ({len(scenarios) - len(done)} not run yet)")
    return "\n".join(lines)


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None
