"""The supervisor: a review of a task's work with a fresh context (agent/supervisor.py)."""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

import pytest
from scripted import call, run_task, sse, words

from meitapo.agent import supervisor
from meitapo.app.chat import ChatError, _outcome
from meitapo.app.tasks import Task

NO_PLAN = "{}"  # the build planner gives up: the general loop does the work
LIBRARY = json.dumps({"start": "", "kind": "library"})  # the check of the changed code
ENDS = json.dumps({"waits": False, "goes_on": False, "options": []})  # the words end the work
PASS = json.dumps({"requirements": [{"requirement": "occupancy stats", "status": "done", "where": "admin.py:1"}],
                   "claims": [], "findings": []})  # fmt: skip
STUB = "def stats(db):\n    return {'occupancy': 0.75}\n"
REAL = "def stats(db):\n    booked = db.booked_minutes()\n    return {'occupancy': booked / db.open_minutes()}\n"
BLOCKS = json.dumps({
    "requirements": [{"requirement": "occupancy stats", "status": "wrong", "where": "admin.py:2"}],
    "claims": [{"claim": "Реалізовано статистику", "label": "wrong", "evidence": "admin.py:2 returns a fixed 0.75"}],
    "findings": [
        {"severity": "P1", "file": "admin.py", "line": 2, "problem": "a fixed number instead of the occupancy",
         "fix": "compute booked minutes over open minutes"},
        {"severity": "P3", "file": "admin.py", "line": 1, "problem": "no docstring", "fix": "add one"},
    ],
})  # fmt: skip


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project" / ".git").mkdir(parents=True)
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def write(content: str) -> bytes:
    return sse(call("write_file", {"path": "~/project/admin.py", "content": content}))


def last_words(chat) -> str:
    return next(m.content for m in reversed(chat.messages) if m.role == "assistant")


def reviews(model) -> list[dict]:
    return [r for r in model.requests if not r.get("stream") and r["messages"][0]["content"] == supervisor.SYSTEM + (
        "\nWrite requirement, evidence, problem and fix in Ukrainian.")]  # fmt: skip


def test_a_stub_called_done_goes_back_and_a_fresh_review_passes_the_fix(home: Path, tmp_path: Path):
    """DeskFlow's AdminService.get_stats returned fixed numbers, and the model said R14's
    stats were implemented. The reviewer sees only the request and the files: the stub
    and the wrong claim go back to the model; a new review looks at the fixed file."""
    said = "Реалізовано статистику."
    chat, model = run_task(
        home, tmp_path, "Напиши admin.py зі статистикою зайнятості.",
        [write(STUB), words(said), words(said), write(REAL), words("Виправив."), words("Виправив.")],
        guided=[NO_PLAN, ENDS, LIBRARY, ENDS, BLOCKS, ENDS, LIBRARY, ENDS, PASS], supervise=True,
    )  # fmt: skip
    notes = [m for m in chat.messages if m.kind == "supervisor"]
    assert len(notes) == 2 and json.loads(notes[0].detail["review"])["blocking"] is True
    told = notes[0].content
    assert "[P1] admin.py:2: a fixed number instead of the occupancy Fix: compute booked minutes" in told
    assert '"Реалізовано статистику": admin.py:2 returns a fixed 0.75' in told
    assert "occupancy stats (wrong) at admin.py:2" in told and "no docstring" not in told  # P3: a note only
    assert notes[1].content == "" and json.loads(notes[1].detail["review"])["blocking"] is False  # shown, not sent
    first, second = reviews(model)
    seen = first["messages"][1]["content"]
    assert "Напиши admin.py зі статистикою зайнятості." in seen and "=== ~/project/admin.py (new)" in seen
    assert "   2     return {'occupancy': 0.75}" in seen and f"last words:\n{said}" in seen
    assert len(first["messages"]) == 2  # a fresh context: no chat, no reasoning of the work
    assert "booked_minutes" in second["messages"][1]["content"]  # the new review sees the fix
    assert (home / "project" / "admin.py").read_text() == REAL
    assert last_words(chat) == "Виправив." and chat.messages[-1] is notes[1]  # the verdict under the words
    assert all(m.kind != "stuck" for m in chat.messages)


PYTHON = shlex.quote(sys.executable)
STUB_PROGRAM = "def stats(db=None):\n    return {'occupancy': 0.75}\n\n\nprint(stats())\n"
REAL_PROGRAM = "def stats(db=None):\n    return {'occupancy': 3 / 4 if db is None else db.ratio()}\n\n\nprint(stats())\n"


def test_the_apps_own_build_is_reviewed_like_the_models_work(home: Path, tmp_path: Path):
    """A project the app built ended at its passing check: no review looked at it, while
    the same files written by the model's own steps were reviewed. Now the same review:
    what blocks goes back to the model, and a fresh review looks at the fix."""
    plan = {"folder": "~/project/stats", "files": [{"path": "admin.py", "purpose": "prints the occupancy"}],
            "start": f"{PYTHON} admin.py", "kind": "program"}  # fmt: skip
    # The check of the changed code runs from the repository's root (~/project has .git).
    program = json.dumps({"start": f"{PYTHON} stats/admin.py", "kind": "program"})
    read = sse(call("read_file", {"path": "~/project/stats/admin.py"}))  # the app wrote it: read before a rewrite
    fixed = sse(call("write_file", {"path": "~/project/stats/admin.py", "content": REAL_PROGRAM}))
    chat, model = run_task(
        home, tmp_path, "Створи в ~/project/stats програму, що друкує статистику зайнятості.",
        [read, fixed, words("Виправив."), words("Виправив.")],
        guided=[json.dumps(plan), STUB_PROGRAM, BLOCKS, ENDS, program, ENDS, PASS], supervise=True,
    )  # fmt: skip
    first, second = reviews(model)
    assert "=== ~/project/stats/admin.py (new)" in first["messages"][1]["content"]  # the build's own file
    notes = [m for m in chat.messages if m.kind == "supervisor"]
    assert [json.loads(n.detail["review"])["blocking"] for n in notes] == [True, False]
    assert "[P1] admin.py:2: a fixed number instead of the occupancy" in notes[0].content  # sent to the model
    assert "a fixed number" in model.stepped[0]["messages"][-1]["content"]
    assert "db.ratio()" in second["messages"][1]["content"]  # the new review sees the fix
    assert (home / "project" / "stats" / "admin.py").read_text() == REAL_PROGRAM
    assert all(m.kind != "stuck" for m in chat.messages)


def test_the_apps_own_repair_is_reviewed(home: Path, tmp_path: Path):
    """The app's repair passed the failing check, the model said so, and the task ended
    unreviewed: the review now looks at the repair's change, as at the model's own."""
    project = home / "project" / "calc"
    project.mkdir()
    (project / "calc.py").write_text("def double(x):\n    return x + x + 1\n")
    (project / "check.py").write_text("from calc import double\n\nassert double(2) == 4, double(2)\nprint('PASS')\n")
    fix = {"cause": "double adds 1.", "action": "edit_file", "path": "calc.py", "old": "    return x + x + 1",
           "new": "    return x + x", "content": "", "command": ""}  # fmt: skip
    passes = json.dumps({"requirements": [{"requirement": "check.py passes", "status": "done", "where": "calc.py:2"}],
                         "claims": [], "findings": []})  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        [words("Виправив double у calc.py, check.py проходить.")],
        guided=[json.dumps({"command": f"{PYTHON} check.py"}), json.dumps(fix), passes], supervise=True,
    )  # fmt: skip
    (review,) = reviews(model)
    seen = review["messages"][1]["content"]
    assert "~/project/calc/calc.py" in seen and "-    return x + x + 1" in seen and "+    return x + x" in seen
    assert "Виправив double у calc.py" in seen  # the words it judges
    note = next(m for m in chat.messages if m.kind == "supervisor")
    assert note.content == "" and json.loads(note.detail["review"])["blocking"] is False  # shown, not sent
    assert chat.messages[-1] is note


def test_the_review_rounds_end_with_an_honest_report(home: Path, tmp_path: Path):
    said = "Готово."
    steps = [write(STUB), words(said), words(said)]
    guided = [NO_PLAN, ENDS, LIBRARY, ENDS, BLOCKS]
    for n in range(2):  # two more rounds: the model "fixes", the review still blocks
        steps += [write(STUB.replace("0.75", f"0.7{n}")), words(said), words(said)]
        guided += [ENDS, LIBRARY, ENDS, BLOCKS]
    steps += [words("Статистика все ще повертає фіксоване число.")]
    chat, model = run_task(home, tmp_path, "Напиши admin.py зі статистикою.", steps, guided=guided, supervise=True)
    assert len(reviews(model)) == 3  # MAX_REVIEWS
    stuck = [m for m in chat.messages if m.kind == "stuck"]
    assert [m.detail["reason"] for m in stuck] == ["review_failed"]
    assert "The last review found: occupancy stats (wrong); admin.py:2: a fixed number" in stuck[0].content
    assert last_words(chat) == "Статистика все ще повертає фіксоване число."
    task = Task(chat_id=chat.id, request="", message_id=chat.messages[1].id)  # [0] is the system message
    assert _outcome(chat, task) == "rejected"  # the board marks the supervisor, not the check, as failed


def test_a_review_that_cannot_be_read_is_said_and_plain_work_is_not_reviewed(home: Path, tmp_path: Path):
    chat, _ = run_task(
        home, tmp_path, "Напиши admin.py.", [write(REAL), words("Готово."), words("Готово.")],
        guided=[NO_PLAN, ENDS, LIBRARY, ENDS, "not json"], supervise=True,
    )  # fmt: skip
    note = next(m for m in chat.messages if m.kind == "supervisor")
    assert note.detail["failed"] and note.content == ""  # shown: the work was not reviewed
    assert last_words(chat) == "Готово."

    (home / "project" / "notes.txt").write_text("buy milk\n")
    read = sse(call("read_file", {"path": "~/project/notes.txt"}))
    chat, model = run_task(
        home, tmp_path / "2", "Що в notes.txt?", [read, words("Купити молоко.")], guided=[ENDS], supervise=True
    )  # fmt: skip
    assert reviews(model) == [] and all(m.kind != "supervisor" for m in chat.messages)  # no code changed


def test_what_the_reviewer_is_shown_fits_the_context(tmp_path: Path):
    root = tmp_path / "p"
    root.mkdir()
    small, big = root / "a.py", root / "b.py"
    small.write_text("x = 1\n")
    big.write_text("y = 2\n" * 3000)
    (root / "c.py").write_text("z = 3\nz = 4\n")
    changed = [
        supervisor.Changed(small, "~/p/a.py", None),
        supervisor.Changed(big, "~/p/b.py", None),
        supervisor.Changed(root / "c.py", "~/p/c.py", "z = 3\n"),
    ]
    text, unseen = supervisor.prompt(["Зроби."], "Tests: pytest.", changed, ["a.py", "b.py"], "Готово.", root, 6000)
    assert unseen == ["~/p/b.py"] and len(text) < 6000
    assert "Changed but not shown (too long for this review): ~/p/b.py" in text
    assert "=== ~/p/c.py (changed)" in text and "+z = 4" in text  # an existing file: its diff
    assert "Project instructions:\nTests: pytest." in text
    assert supervisor.budget(32768) > supervisor.budget(8192) == supervisor.budget(0)


def test_the_reviewer_checks_the_plan_steps_the_model_marked_done(tmp_path: Path):
    """Each step the model marked done is one more claim for the reviewer to check."""
    (tmp_path / "a.py").write_text("x = 1\n")
    changed = [supervisor.Changed(tmp_path / "a.py", "~/p/a.py", None)]
    plan = "1. [x] Write the models\n2. [ ] Write the API"
    text, _ = supervisor.prompt(["Зроби."], "", changed, ["a.py"], "Готово.", tmp_path, 6000, plan=plan)
    assert text.endswith(f"([x] it says done, [ ] not done):\n{plan}")
    assert "plan" not in supervisor.prompt(["Зроби."], "", changed, ["a.py"], "Готово.", tmp_path, 6000)[0]


def test_a_syntax_error_the_app_does_not_find_is_dismissed(home: Path, tmp_path: Path):
    """Gemma 4 12B, reviewing, reported a P0 syntax error in a file that parsed, twice; the
    model chased it until the same step was refused. The app parsed the file: the finding
    is kept in the form as dismissed and never sent; a real one still blocks."""
    false_syntax = json.dumps({"requirements": [], "claims": [], "findings": [
        {"severity": "P0", "kind": "syntax", "file": "admin.py", "line": 2, "problem": "a ')' where ']' belongs",
         "fix": "use ']'"}]})  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "Напиши admin.py зі статистикою зайнятості.", [write(REAL), words("Готово."), words("Готово.")],
        guided=[NO_PLAN, ENDS, LIBRARY, ENDS, false_syntax], supervise=True,
    )  # fmt: skip
    note = next(m for m in chat.messages if m.kind == "supervisor")
    form = json.loads(note.detail["review"])
    assert form["blocking"] is False and form["findings"] == [] and form["dismissed"][0]["kind"] == "syntax"
    assert note.content == ""  # not sent to the model
    seen = reviews(model)[0]["messages"][1]["content"]
    assert "(read by the app: it parses, with no syntax error)" in seen
    assert supervisor.parses(home / "project" / "admin.py")
    assert not supervisor.parses(tmp_path / "missing.py")


@pytest.mark.parametrize(
    ("quoted", "blocks"),
    [
        ("return {'occupancy': booked / (db.open_minutes() - 1)}", False),  # the old line, gone
        ("return {'occupancy':  booked / db.open_minutes()}", True),  # in the file (spacing aside)
    ],
)
def test_a_finding_that_quotes_a_line_not_in_the_file_is_dismissed(
    home: Path, tmp_path: Path, quoted: str, blocks: bool
):
    """Qwen3 1.7B, reviewing a fix that had passed its check, reported the old line as
    still there; the model changed the working code after it and broke it."""
    finding = json.dumps({"requirements": [], "claims": [], "findings": [
        {"severity": "P1", "kind": "logic", "file": "admin.py", "line": 3, "code": quoted,
         "problem": "divides by one too few", "fix": "divide by open_minutes()"}]})  # fmt: skip
    chat, _ = run_task(
        home, tmp_path, "Напиши admin.py зі статистикою зайнятості.", [write(REAL), words("Готово."), words("Готово.")],
        guided=[NO_PLAN, ENDS, LIBRARY, ENDS, finding, json.dumps({"requirements": [], "claims": [], "findings": []})],
        supervise=True,
    )  # fmt: skip
    form = json.loads(next(m for m in chat.messages if m.kind == "supervisor").detail["review"])
    assert form["blocking"] is blocks and len(form["dismissed"]) == (0 if blocks else 1)


def test_the_review_judges_the_contract_items_and_adds_none(home: Path, tmp_path: Path):
    """Qwen3.5 2B reviewed its own model's work with a requirement taken from the model's
    words ("the function returns `;`"), and the model broke the code to meet it. With a
    contract the requirements are its items, by number: one past them is dropped."""
    item = "admin.py рахує зайнятість із заброньованих і відкритих хвилин"
    wrong = "код не змінюється"  # a small model's contract, for a request to write code
    contract = json.dumps({"changes": True, "done_when": [item, wrong]}, ensure_ascii=False)
    form = json.dumps({"requirements": [{"item": 1, "status": "done", "where": "admin.py:2"},
                                        {"item": 2, "status": "not_asked", "where": ""},
                                        {"item": 3, "status": "missing", "where": ""},
                                        {"item": 1, "status": "wrong", "where": ""}],
                       "claims": [], "findings": []})  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "Напиши admin.py зі статистикою зайнятості.", [write(REAL), words("Готово."), words("Готово.")],
        guided=[NO_PLAN, ENDS, LIBRARY, ENDS, form], supervise=True, contracts=[contract],
    )  # fmt: skip
    shown = [c for m in chat.messages for c in m.tool_calls if c.name == "task_contract"]
    assert len(shown) == 1 and item in shown[0].output  # the user sees it, before the write
    calls = next(m for m in chat.messages if m.tool_calls).tool_calls
    assert [c.name for c in calls] == ["task_contract", "write_file"]
    # Written once and said so: the step the app added does not make the write a repeat.
    assert calls[1].status == "done" and calls[1].output.startswith("Created")
    review = next(r for r in model.requests if not r.get("stream") and "contract" in r["messages"][0]["content"])
    assert f"1. {item}" in review["messages"][1]["content"]
    assert "item" in review["response_format"]["json_schema"]["schema"]["properties"]["requirements"]["items"]["properties"]
    verdict = json.loads(next(m for m in chat.messages if m.kind == "supervisor").detail["review"])
    assert verdict["blocking"] is False
    assert verdict["requirements"] == [  # the first verdict on an item counts; the third item does not exist
        {"requirement": item, "status": "done", "where": "admin.py:2"},
        {"requirement": wrong, "status": "not_asked", "where": ""},
    ]


def test_the_user_changes_the_contract_while_the_task_runs(home: Path, tmp_path: Path):
    """The pipeline's contract is agreed with the user: the user may change it while the
    task runs. The model is told before its next step (the contract's own step is not
    rewritten, the prompt cache keeps the history) and the review judges the new one."""
    first = json.dumps({"changes": True, "done_when": ["admin.py існує"]}, ensure_ascii=False)
    form = json.dumps({"requirements": [{"item": 1, "status": "done", "where": "admin.py:2"}],
                       "claims": [], "findings": []})  # fmt: skip
    services = []

    def made(service):
        services.append(service)
        return service.create()

    def edit_then_read() -> bytes:  # the user edits while the model makes its next step
        service = services[0]
        target = service.get(service.list()[0]["id"])  # the one chat of this test
        shown = next(c for m in target.messages for c in m.tool_calls if c.name == "task_contract")
        service.edit_contract(target.id, shown.id, True, ["admin.py рахує зайнятість", "  ", "admin.py рахує зайнятість"])
        return sse(call("read_file", {"path": "~/project/admin.py"}))

    chat, model = run_task(
        home, tmp_path, "Напиши admin.py зі статистикою зайнятості.",
        [write(REAL), edit_then_read, words("Готово."), words("Готово.")],
        guided=[NO_PLAN, ENDS, LIBRARY, ENDS, form], supervise=True, contracts=[first], chat=made,
    )  # fmt: skip
    told = [m for m in chat.messages if m.kind == "contract"]
    assert len(told) == 1 and "1. admin.py рахує зайнятість" in told[0].content
    shown = next(c for m in chat.messages for c in m.tool_calls if c.name == "task_contract")
    assert json.loads(shown.detail["done_when"]) == ["admin.py рахує зайнятість"] and shown.detail["edited"] == "yes"
    assert "admin.py існує" in shown.output  # what the model was shown then stays as it was
    review = next(r for r in model.requests if not r.get("stream") and "contract" in r["messages"][0]["content"])
    assert "1. admin.py рахує зайнятість" in review["messages"][1]["content"]
    assert "admin.py існує" not in review["messages"][1]["content"]
    with pytest.raises(ChatError) as late:  # the task is over: its review was made
        services[0].edit_contract(chat.id, shown.id, True, ["x"])
    assert late.value.code == "contract.not_running"
