"""The guard (agent/guard.py, decision 94): the risks a command's words show, and the user is
asked about them every time, even when a rule of the user's allows the command."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from meitapo.agent.guard import assess
from meitapo.agent.permissions import CommandRule
from scripted import call, run_task, sse, words

DONE = json.dumps({"waits": False, "goes_on": False, "options": []})


@pytest.mark.parametrize(
    ("command", "risks"),
    [
        ("pytest -q", ()),
        ("make test && ls -la", ()),
        ("git status", ()),
        ("git -C repo log --oneline", ()),
        ("git reset HEAD~1", ()),
        ("npm install left-pad", ()),
        ("echo rm -rf x", ()),  # a word, not a command
        ("touch made", ()),
        ("rm -rf build", ("deletes",)),
        ("rm $(echo x)", ()),  # the app cannot read it: the rules ask, the guard does not judge
        ("find . -name '*.pyc' -delete", ("deletes",)),
        ("git clean -fdx", ("deletes",)),
        ("git reset --hard HEAD~1", ("deletes",)),
        ("xargs rm", ("deletes",)),  # a wrapper: the command it runs is the one read
        ("make test && rm -rf build", ("deletes",)),
        ("curl https://example.org", ("sends",)),
        ("ssh host ls", ("sends",)),
        ("git push origin main", ("sends",)),
        ("git -C repo push", ("sends",)),
        ("npm publish", ("sends",)),
        ("docker push image", ("sends",)),
        ("gh issue list", ("sends",)),
        ("sudo apt install x", ("elevates", "installs")),
        ("sudo -u bob rm x", ("elevates", "deletes")),
        ("npm install -g left-pad", ("installs",)),
        ("dnf install x", ("installs",)),
        ("kill 1234", ("stops",)),
        ("pkill -f server", ("stops",)),
    ],
)
def test_the_words_show_the_risks_of_a_command(command: str, risks: tuple[str, ...]):
    assert assess(command) == risks


def test_a_risk_is_named_once_however_often_it_comes_up():
    assert assess("rm a && rm b; rm c") == ("deletes",)


# -- in a task: a rule of the user's does not let a risky command run unasked --------------


def allow(pattern: str) -> CommandRule:
    return CommandRule(pattern=pattern, effect="allow", folder="")


def _task(home: Path, tmp_path: Path, command: str, decide: str, rules: list[CommandRule]):
    step = call("run_command", {"command": command, "cwd": "~/project"})
    return run_task(
        home, tmp_path, "Запусти.", [sse(step), words("Готово.")], guided=[DONE], trusted=(),
        decide=decide, rules=rules,
    )  # fmt: skip


def _commands(chat):
    return [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project").mkdir(parents=True)
    return home.resolve()


def test_a_rule_that_allows_a_risky_command_still_asks_and_the_user_can_refuse(home: Path, tmp_path: Path):
    (home / "project" / "made").write_text("x")
    chat, _ = _task(home, tmp_path, "rm -f made", decide="reject", rules=[allow("rm *")])
    card = _commands(chat)[0]
    assert (home / "project" / "made").exists()  # refused: not removed
    assert card.status == "rejected" and card.command.status == "rejected"
    assert card.command.risks == ["deletes"] and card.command.rules == []
    assert card.command.suggest == []  # no rule is offered for a risky command


def test_the_user_may_allow_a_risky_command_once(home: Path, tmp_path: Path):
    (home / "project" / "made").write_text("x")
    chat, _ = _task(home, tmp_path, "rm -f made", decide="approve", rules=[allow("rm *")])
    card = _commands(chat)[0]
    assert not (home / "project" / "made").exists()
    assert card.command.status == "done" and card.approved == "once"
    assert card.command.risks == ["deletes"] and card.command.rules == []


def test_a_command_without_a_risk_runs_by_the_rule_as_before(home: Path, tmp_path: Path):
    chat, _ = _task(home, tmp_path, "touch made", decide="reject", rules=[allow("touch *")])
    card = _commands(chat)[0]
    assert (home / "project" / "made").exists()
    assert card.command.status == "done" and card.command.risks == [] and card.command.rules == ["touch *"]
