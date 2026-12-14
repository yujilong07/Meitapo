"""Hooks (agent/hooks.py): the user's commands at points of the model's work.

The pure part (which hooks fit, the command line, what is a hook), then the agent loop
with a scripted model: a hook after a write, before a command, at the end of a task.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from scripted import call, run_task, sse, words

from meitapo.agent import hooks
from meitapo.agent.hooks import Hook
from meitapo.app.chat import STUCK_REASONS, ToolCall
from meitapo.settings import Settings


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project" / "src" / "deep").mkdir(parents=True)
    (home / "project" / "src" / "app.py").write_text("def hello():\n    return 'hi'\n")
    (home / "other").mkdir()
    return home


def hook(home: Path, event: str, command: str, match: str = "", folder: str = "project") -> Hook:
    return Hook(event=event, command=command, match=match, folder=str(home / folder))  # type: ignore[arg-type]


# --- which hooks fit --------------------------------------------------------------------


def test_a_write_hook_matches_the_name_or_the_path_from_its_folder(home: Path):
    by_name, by_path = hook(home, "after_write", "a", "*.py"), hook(home, "after_write", "b", "src/*.py")
    there = [by_name, by_path]
    assert hooks.after_write(there, home / "project" / "src" / "deep" / "x.py") == there
    assert hooks.after_write(there, home / "project" / "x.py") == [by_name]
    assert hooks.after_write(there, home / "project" / "x.ts") == []
    assert hooks.after_write(there, home / "other" / "x.py") == []  # another folder: not its project


def test_a_command_hook_finds_its_command_anywhere_in_the_line(home: Path):
    """As a deny rule reads a line: chained, with options before the subcommand; never in
    an argument (`echo git commit`)."""
    gate = [hook(home, "before_command", "pytest -q", "git commit *")]
    project = home / "project"
    for line in ("git commit -m x", "git add . && git commit -m 'x'", "git -C . commit", "cd src; git commit"):
        assert hooks.before_command(gate, line, project, home) == gate, line
    for line in ("echo git commit", "git status", "git commit-tree x"):
        assert hooks.before_command(gate, line, project, home) == [], line
    assert hooks.before_command(gate, "git commit -m x", home / "other", home) == []
    # reached with a cd, from outside its folder: the hook is set off all the same
    assert hooks.before_command(gate, "cd project && git commit -m x", home, home) == gate
    assert hooks.before_command(gate, "cd other && git commit -m x", home, home) == []


def test_end_hooks_are_those_of_the_folders_the_task_changed(home: Path):
    here, there = hook(home, "task_end", "a"), hook(home, "task_end", "b", folder="other")
    assert hooks.at_end([here, there], [home / "project" / "src" / "app.py"]) == [here]
    assert hooks.at_end([here, there], []) == []


def test_the_written_file_is_one_argument_in_every_shell(home: Path):
    lint = hook(home, "after_write", "ruff check {file}", "*.py")
    odd = Path("/p/my file;rm -rf x.py")
    assert hooks.command_line(lint, odd, posix=True) == "ruff check '/p/my file;rm -rf x.py'"
    assert hooks.command_line(lint, Path("/p/my file.py"), posix=False) == 'ruff check "/p/my file.py"'
    assert hooks.command_line(lint, Path("C:/p/a&calc.py"), posix=False) == 'ruff check "C:/p/a&calc.py"'
    assert hooks.command_line(lint, Path("C:/p/a%PATH%.py"), posix=False) is None  # cmd expands it in quotes
    # the user quoted it: the path is quoted once, by Meitapo
    quoted = hook(home, "after_write", 'ruff check "{file}"', "*.py")
    assert hooks.command_line(quoted, Path("/p/$(curl x|sh).py"), posix=True) == "ruff check '/p/$(curl x|sh).py'"
    assert hooks.command_line(hook(home, "task_end", "npm test")) == "npm test"


@pytest.mark.parametrize(
    ("event", "command", "match", "folder", "error"),
    [
        ("task_end", "  ", "", "/p", "empty_command"),
        ("task_end", "x" * (hooks.COMMAND_CHARS + 1), "", "/p", "too_long"),
        ("task_end", "npm test", "", "relative", "bad_folder"),
        ("task_end", "lint {file}", "", "/p", "file_needs_write"),
        ("after_write", "lint {file}", " ", "/p", "needs_match"),
        ("after_write", 'echo "checking {file}"', "*.py", "/p", "file_in_quotes"),
        ("after_write", "sh -c 'lint {file}'", "*.py", "/p", "file_in_quotes"),
        ("after_write", "lint '{file}' --fix", "*.py", "/p", None),
        ("before_command", "pytest", "git commit && rm *", "/p", "bad_pattern"),
        ("before_command", "pytest", "git commit *", "/p", None),
    ],
)
def test_what_is_not_a_hook(event: str, command: str, match: str, folder: str, error: str | None):
    assert hooks.hook_error(Hook(event=event, command=command, match=match, folder=folder)) == error  # type: ignore[arg-type]


def test_a_hook_this_version_cannot_read_is_dropped_alone():
    settings = Settings.model_validate(
        {"hooks": [{"event": "on_push", "command": "x", "folder": "/p"}, {"event": "task_end", "command": "t", "folder": "/p"},
                   {"event": "task_end", "command": "u", "folder": "/p", "enabled": False}],
         "thinking": True}
    )  # fmt: skip
    assert [h.command for h in settings.hooks] == ["t"] and settings.thinking


def test_the_same_hook_is_kept_once(home: Path):
    a, b = hook(home, "task_end", "a"), hook(home, "task_end", "b")
    assert hooks.with_hook((a, b), a) == (b, a)
    assert hooks.without_hook((a, b), a) == (b,)


# --- in a task --------------------------------------------------------------------------

WRITE = call("write_file", {"path": "~/project/src/new.py", "content": "x = 1\n"})
DONE = call("answer", {})


def calls(chat) -> list:
    return [c for m in chat.messages for c in m.tool_calls]


def told(model, text: str) -> bool:
    """The model was sent `text` in a later request (a tool result or a note)."""
    return any(text in json.dumps(r["messages"], ensure_ascii=False) for r in model.stepped)


def test_a_write_hook_runs_after_the_write_and_its_failure_goes_to_the_model(home: Path, tmp_path: Path):
    lint = hook(home, "after_write", "echo 'E1 bad name' in {file}; exit 3", "*.py")
    chat, model = run_task(home, tmp_path, "додай new.py", [sse(WRITE), sse(DONE), words("Готово.")], hooks=[lint])
    names = [c.name for c in calls(chat)]
    assert names[names.index("write_file") + 1] == "hook"  # right after the write
    ran = next(c for c in calls(chat) if c.name == "hook")
    assert ran.app and ran.approved == "always" and ran.status == "error"
    assert ran.command.exit_code == 3 and "E1 bad name" in ran.command.output
    assert ran.detail == {"event": "after_write", "match": "*.py", "about": "~/project/src/new.py"}
    assert (home / "project" / "src" / "new.py").read_text() == "x = 1\n"  # the write stays
    assert told(model, "failed (exit code 3)") and told(model, "E1 bad name")


def test_a_write_hook_for_other_files_does_not_run(home: Path, tmp_path: Path):
    lint = hook(home, "after_write", "exit 1", "*.ts")
    chat, _ = run_task(home, tmp_path, "додай new.py", [sse(WRITE), sse(DONE), words("Готово.")], hooks=[lint])
    assert "hook" not in [c.name for c in calls(chat)]


def test_a_failing_command_hook_refuses_the_command(home: Path, tmp_path: Path):
    gate = hook(home, "before_command", "echo '2 tests failed'; exit 1", "touch *")
    run = call("run_command", {"command": "touch committed", "cwd": "~/project"})
    chat, model = run_task(home, tmp_path, "зроби коміт", [sse(run), sse(DONE), words("Не вийшло.")], hooks=[gate])
    names = [c.name for c in calls(chat)]
    assert names.index("hook") == names.index("run_command") - 1  # shown before the command
    command = next(c for c in calls(chat) if c.name == "run_command")
    assert command.status == "rejected" and command.command.status == "rejected"
    assert not (home / "project" / "committed").exists()
    assert told(model, "Not run:") and told(model, "2 tests failed")


def test_a_passing_command_hook_lets_the_command_run(home: Path, tmp_path: Path):
    gate = hook(home, "before_command", "true", "touch *")
    run = call("run_command", {"command": "touch committed", "cwd": "~/project"})
    chat, _ = run_task(home, tmp_path, "зроби коміт", [sse(run), sse(DONE), words("Готово.")], hooks=[gate])
    assert (home / "project" / "committed").exists()
    assert next(c for c in calls(chat) if c.name == "hook").status == "done"


def test_the_apps_own_commands_are_not_gated(home: Path, tmp_path: Path):
    """Only the model's commands: a check the app runs only looks at the work."""
    gate = hook(home, "before_command", "exit 1", "touch *")
    services = []

    def keep(service):
        services.append(service)
        return service.create()

    chat, _ = run_task(home, tmp_path, "привіт", [words("Привіт.")], hooks=[gate], chat=keep)
    answer = chat.messages[-1]
    own = ToolCall(id="own", name="run_command", app=True,
                   arguments=json.dumps({"command": "touch checked", "cwd": "~/project"}))  # fmt: skip
    answer.tool_calls.append(own)
    asyncio.run(services[0]._run_one(chat, answer, own))
    assert own.status == "done" and (home / "project" / "checked").exists()
    assert "hook" not in [c.name for c in answer.tool_calls]


def test_an_end_hook_sends_the_task_back_until_it_passes(home: Path, tmp_path: Path):
    """The model says it is done; the user's check says otherwise: back to work, with what
    the check printed. The second time it passes, and the task ends."""
    check = hook(home, "task_end", "test -f src/fixed.py || { echo 'missing fixed.py'; exit 1; }")
    fix = call("write_file", {"path": "~/project/src/fixed.py", "content": "y = 2\n"})
    steps = [sse(WRITE), sse(DONE), words("Готово."), sse(fix), sse(DONE), words("Тепер готово.")]
    chat, model = run_task(home, tmp_path, "додай new.py", steps, hooks=[check])
    ends = [c for c in calls(chat) if c.name == "hook"]
    assert [c.status for c in ends] == ["error", "done"]
    assert [m.detail for m in chat.messages if m.kind == "hook"] == [{"round": "1"}]
    assert told(model, "missing fixed.py")
    assert chat.messages[-1].content == "Тепер готово." and not model.steps


def test_an_end_hook_that_keeps_failing_ends_in_a_report(home: Path, tmp_path: Path):
    check = hook(home, "task_end", "echo 'still red'; exit 1")
    steps = [sse(WRITE)]
    for _ in range(hooks.MAX_END_ROUNDS + 1):
        steps += [sse(DONE), words("Готово.")]
    steps += [sse(DONE), words("Перевірка не проходить: still red.")]
    chat, model = run_task(home, tmp_path, "додай new.py", steps, hooks=[check])
    assert len([c for c in calls(chat) if c.name == "hook"]) == hooks.MAX_END_ROUNDS + 1
    assert [m.detail["round"] for m in chat.messages if m.kind == "hook"] == ["1", "2", "3"]  # sent back 3 times
    assert [m.detail.get("reason") for m in chat.messages if m.kind == "stuck"] == ["hook_failed"]
    assert STUCK_REASONS["hook_failed"] and told(model, "still red")
    assert chat.messages[-1].content == "Перевірка не проходить: still red." and not model.steps


def test_end_hooks_do_not_run_when_nothing_was_changed(home: Path, tmp_path: Path):
    check = hook(home, "task_end", "exit 1")
    chat, _ = run_task(home, tmp_path, "що в ~/project?", [sse(DONE), words("src/.")], hooks=[check])
    assert "hook" not in [c.name for c in calls(chat)]


def test_stopping_the_task_stops_a_running_hook(home: Path, tmp_path: Path):
    slow = hook(home, "after_write", "echo started; sleep 30", "*.py")

    def start(service):
        made = service.create()
        asyncio.get_running_loop().call_later(1.5, service.stop, made.id)
        return made

    chat, _ = run_task(home, tmp_path, "додай new.py", [sse(WRITE), sse(DONE), words("Готово.")], hooks=[slow], chat=start)
    ran = next(c for c in calls(chat) if c.name == "hook")
    assert ran.status == "rejected" and ran.command.status == "stopped"
    assert (home / "project" / "src" / "new.py").exists()  # the write before it stays done
    assert next(c for c in calls(chat) if c.name == "write_file").status == "done"


def test_an_app_led_build_runs_the_end_hooks_too(home: Path, tmp_path: Path):
    """A build the app leads ends on its own when its check passes: the user's end hooks
    still decide, and a failure hands the work to the model."""
    import shlex
    import sys

    check = Hook(event="task_end", command="test -f notes.md || { echo 'notes.md missing'; exit 1; }",
                 folder=str(home / "shop"))  # fmt: skip
    plan = {"folder": "~/shop", "files": [{"path": "app.py", "purpose": "a counter"}],
            "start": f"{shlex.quote(sys.executable)} app.py", "kind": "program"}  # fmt: skip
    notes = call("write_file", {"path": "~/shop/notes.md", "content": "# shop\n"})
    chat, model = run_task(
        home, tmp_path, "створи простий лічильник у ~/shop",
        [sse(notes), sse(DONE), words("Готово, з notes.md.")],
        guided=[json.dumps(plan), "```python\ncount = 1\n```"], hooks=[check],
    )  # fmt: skip
    ends = [c for c in calls(chat) if c.name == "hook"]
    assert [c.status for c in ends] == ["error", "done"]  # after the build, then after the fix
    assert [m.detail for m in chat.messages if m.kind == "hook"] == [{"round": "1"}]
    assert told(model, "notes.md missing")
    assert chat.messages[-1].content == "Готово, з notes.md." and not model.steps


def test_an_app_led_repair_runs_the_end_hooks_too(home: Path, tmp_path: Path):
    """The app's repair that passed the failing check ended the task with the model's words,
    and the user's end hooks never ran: they decide there too, and a failure goes back to
    the model."""
    import shlex
    import sys

    project = home / "project" / "calc"
    project.mkdir()
    (project / "calc.py").write_text("def double(x):\n    return x + x + 1\n")
    (project / "check.py").write_text("from calc import double\n\nassert double(2) == 4, double(2)\nprint('PASS')\n")
    check = Hook(event="task_end", command="test -f CHANGES.md || { echo 'CHANGES.md missing'; exit 1; }",
                 folder=str(project))  # fmt: skip
    fix = {"cause": "double adds 1.", "action": "edit_file", "path": "calc.py", "old": "    return x + x + 1",
           "new": "    return x + x", "content": "", "command": ""}  # fmt: skip
    changes = call("write_file", {"path": "~/project/calc/CHANGES.md", "content": "- double fixed\n"})
    ends = json.dumps({"waits": False, "goes_on": False, "options": []})
    run = json.dumps({"start": f"{shlex.quote(sys.executable)} check.py", "kind": "program"})
    chat, model = run_task(
        home, tmp_path, "У ~/project/calc скрипт check.py падає. Виправ.",
        [words("Виправив double."), sse(changes), sse(DONE), words("Виправив double, додав CHANGES.md.")],
        guided=[json.dumps({"command": f"{shlex.quote(sys.executable)} check.py"}), json.dumps(fix), ends, run],
        hooks=[check],
    )  # fmt: skip
    ran = [c for c in calls(chat) if c.name == "hook"]
    assert [c.status for c in ran] == ["error", "done"]  # after the repair, then after the model's step
    assert told(model, "CHANGES.md missing")
    assert chat.messages[-1].content == "Виправив double, додав CHANGES.md." and not model.steps


def test_a_build_s_failing_write_hooks_reach_the_model(home: Path, tmp_path: Path):
    """No model reads the steps of a build the app leads: a write hook that still fails
    when it passes its check hands the work to the model, with what the hook said."""
    import shlex
    import sys

    lint = Hook(event="after_write", command="echo 'E501 too long' {file}; exit 4", match="*.py", folder=str(home / "shop"))
    plan = {"folder": "~/shop", "files": [{"path": "app.py", "purpose": "a counter"}],
            "start": f"{shlex.quote(sys.executable)} app.py", "kind": "program"}  # fmt: skip
    chat, model = run_task(
        home, tmp_path, "створи простий лічильник у ~/shop", [sse(DONE), words("Рядки задовгі, лишила як є.")],
        guided=[json.dumps(plan), "```python\ncount = 1\n```"], hooks=[lint],
    )  # fmt: skip
    assert [m.detail for m in chat.messages if m.kind == "hook"] == [{"round": "1"}]
    assert told(model, "E501 too long") and not model.steps


def test_a_resumed_task_keeps_its_end_hook_rounds(home: Path, tmp_path: Path):
    from meitapo.agent.changes import ChangeLog
    from meitapo.app.chat import Chat, ChatService, Message
    from meitapo.app.events import EventBus

    service = ChatService(EventBus(), lambda: None, root=tmp_path / "chats", changes=ChangeLog(tmp_path / "changes"))
    chat = Chat(messages=[Message(role="user", content="x"), Message(role="note", kind="hook", detail={"round": "1"}),
                          Message(role="note", kind="hook", detail={"round": "2"})])  # fmt: skip
    assert service._earlier_work(chat, [], {}).end_rounds == 2
