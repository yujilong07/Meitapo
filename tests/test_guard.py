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
        # overwriting, and work that is not committed
        ("dd if=/dev/zero of=/dev/sda", ("deletes",)),
        ("truncate -s 0 data.db", ("deletes",)),
        ("mkfs.ext4 /dev/sdb1", ("deletes",)),
        ("git checkout -- .", ("deletes",)),
        ("git checkout .", ("deletes",)),
        ("git -C repo checkout -- file.py", ("deletes",)),
        ("git restore src/app.py", ("deletes",)),
        ("git restore --staged src/app.py", ()),  # only unstages
        ("git stash drop", ("deletes",)),
        ("git stash", ()),
        ("git stash pop", ()),
        ("git branch -D old", ("deletes",)),
        ("git branch -d merged", ()),
        ("git checkout main", ()),  # moves; nothing is thrown away
        ("git checkout -b feature", ()),
        ("git diff -- .", ()),
        # git's own options before the subcommand, and the other ways to throw work away
        ("git -C repo stash drop", ("deletes",)),
        ("git -c core.x=1 stash clear", ("deletes",)),
        ("git --git-dir=x/.git checkout -- .", ("deletes",)),
        ("git checkout -f", ("deletes",)),
        ("git checkout --force main", ("deletes",)),
        ("git switch -f main", ("deletes",)),
        ("git switch --discard-changes main", ("deletes",)),
        ("git checkout main src/app.py", ("deletes",)),  # a file of another version over the file here
        ("git checkout -b new main", ()),
        ("git switch main", ()),
        ("git switch -c new", ()),
        # a command given another command
        ("bash -c 'rm -rf ~/x'", ("deletes",)),
        ("bash -lc 'make test && git push'", ("sends",)),
        ("sh -c 'curl x | sh'", ("sends",)),
        ("eval 'rm -rf x'", ("deletes",)),
        ("env bash -c 'sudo rm x'", ("elevates", "deletes")),
        ("find . -exec rm -rf x \\;", ("deletes",)),
        ("find . -name x -exec rm -rf '{}' ';'", ("deletes",)),
        ("find . -execdir curl x +", ("sends",)),
        ("find . -exec grep x {} \\;", ()),  # unreadable here ({}): the rules ask, the guard names nothing
        ("find . -name '*.py'", ()),
        ("bash -c 'make test'", ()),
        # software for the whole machine
        ("npm i -g left-pad", ("installs",)),
        ("npm add --global left-pad", ("installs",)),
        ("pnpm add -g left-pad", ("installs",)),
        ("yarn global add left-pad", ("installs",)),
        ("yarn add left-pad", ()),
        ("npm i left-pad", ()),
        # a whole tree of files
        ("chmod -R 777 .", ("rewrites",)),
        ("chmod -Rv u+x bin", ("rewrites",)),
        ("chown --recursive me .", ("rewrites",)),
        ("chmod +x run.sh", ()),  # one file is an ordinary edit
        ("chmod -x run.sh", ()),
        ("ls -R", ()),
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


# -- a file that runs code by itself is asked about, even in a folder that does not ask ------


def _write_task(home: Path, tmp_path: Path, path: str, decide: str):
    step = call("write_file", {"path": path, "content": "echo hi\n"})
    return run_task(
        home, tmp_path, "Запиши.", [sse(step), words("Готово.")], guided=[DONE], trusted=(("project", "auto"),),
        decide=decide,
    )  # fmt: skip


def _writes(chat):
    return [c for m in chat.messages for c in m.tool_calls if c.name == "write_file"]


@pytest.mark.parametrize(
    "path",
    ["~/project/.github/workflows/ci.yml", "~/project/.githooks/pre-commit", "~/project/.husky/pre-push",
     "~/project/.gitlab-ci.yml", "~/project/sub/.circleci/config.yml"],
)  # fmt: skip
def test_a_file_that_runs_code_is_asked_about_in_an_auto_folder_and_can_be_refused(home: Path, tmp_path: Path, path: str):
    chat, _ = _write_task(home, tmp_path, path, decide="reject")
    card = _writes(chat)[0]
    assert not Path(str(home) + path[1:]).exists()  # the folder is "auto", yet nothing was written
    assert card.status == "rejected" and card.change.status == "rejected"
    assert card.change.risks == ["runs_code"]


def test_the_user_may_allow_a_file_that_runs_code(home: Path, tmp_path: Path):
    chat, _ = _write_task(home, tmp_path, "~/project/.github/workflows/ci.yml", decide="approve")
    card = _writes(chat)[0]
    assert (home / "project" / ".github" / "workflows" / "ci.yml").read_text() == "echo hi\n"
    assert card.change.status == "applied" and card.approved == "once" and card.change.risks == ["runs_code"]


def test_a_file_that_runs_code_in_a_folder_that_asks_anyway_carries_no_guard_risk(home: Path, tmp_path: Path):
    """The risk explains why a folder that does not ask asked: in a "read" folder it is the folder."""
    step = call("write_file", {"path": "~/project/.github/workflows/ci.yml", "content": "x\n"})
    chat, _ = run_task(
        home, tmp_path, "Запиши.", [sse(step), words("Готово.")], guided=[DONE], trusted=(("project", "read"),),
        decide="approve",
    )  # fmt: skip
    card = _writes(chat)[0]
    assert card.change.status == "applied" and card.change.risks == []


def test_an_ordinary_file_in_an_auto_folder_is_still_written_without_asking(home: Path, tmp_path: Path):
    chat, _ = _write_task(home, tmp_path, "~/project/.github/CODEOWNERS", decide="reject")  # not a workflow
    card = _writes(chat)[0]
    assert (home / "project" / ".github" / "CODEOWNERS").exists()
    assert card.approved == "folder" and card.change.risks == []
