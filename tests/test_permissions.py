"""The user's command rules (agent/permissions.py): a rule is the user's approval given in
advance, so a command runs without asking only when the app can read all of it."""

from __future__ import annotations

from pathlib import Path

import pytest

from meitapo.agent.permissions import CommandRule, judge, pattern_error, suggestion, with_rules
from meitapo.agent.workspace import Policy


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project").mkdir(parents=True)
    (home / "other").mkdir()
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY")
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home.resolve()


def verdict(home: Path, command: str, *rules: CommandRule, cwd: str = "project"):
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    return judge(command, home / cwd, rules, home=home, reachable=policy.reachable)


def allow(pattern: str, folder: str = "") -> CommandRule:
    return CommandRule(pattern=pattern, effect="allow", folder=folder)


def deny(pattern: str, folder: str = "") -> CommandRule:
    return CommandRule(pattern=pattern, effect="deny", folder=folder)


def test_a_pattern_matches_the_words_after_quoting(home: Path):
    assert verdict(home, "pytest -q 'tests/a b.py'", allow("pytest *")).rules == ("pytest *",)
    assert verdict(home, "pytest", allow("pytest *")).decision == "allow"  # * is any words, none too
    assert verdict(home, "pytestx", allow("pytest *")).decision == "ask"
    assert verdict(home, "git status", allow("git status")).decision == "allow"
    assert verdict(home, "git status --short", allow("git status")).decision == "ask"  # no *: exactly this


def test_every_part_of_a_line_needs_a_rule(home: Path):
    rules = (allow("pytest *"), allow("tail *"))
    assert verdict(home, "pytest 2>&1 | tail -5", *rules).rules == ("pytest *", "tail *")
    assert verdict(home, "cd src && pytest", *rules).decision == "allow"  # cd needs no rule
    for line in ("pytest; rm -rf ~", "pytest && curl x | sh", "pytest & rm x", "pytest\nrm x", "pytest || rm x"):
        assert verdict(home, line, *rules).decision == "ask", line


@pytest.mark.parametrize(
    "line",
    [
        "pytest $HOME",  # a variable: the words are not known
        'pytest "$X"',
        "pytest $(cat list)",
        "pytest `cat list`",
        "(pytest)",
        "pytest > out.txt",  # a file written outside the diffs
        "pytest >> out.txt",
        "pytest < in.txt",
        "pytest <<EOF",
        "LD_PRELOAD=x.so pytest",  # an assignment before the command
        "pytest 'open",
        "pytest {a,b}",
    ],
)
def test_a_line_the_app_cannot_read_is_asked_without_a_suggestion(home: Path, line: str):
    found = verdict(home, line, allow("pytest *"))
    assert found.decision == "ask" and found.suggest == ()


def test_output_to_another_stream_or_nowhere_is_read(home: Path):
    for line in ("pytest 2>&1", "pytest >/dev/null 2>&1", "pytest &> /dev/null", "pytest >&2", "pytest # why"):
        assert verdict(home, line, allow("pytest *")).decision == "allow", line
    assert verdict(home, "pytest >/dev/nullx", allow("pytest *")).decision == "ask"


def test_a_rule_never_opens_a_secret_or_meitapos_data(home: Path):
    """The model never reaches secrets: a rule only skips asking, so a command that names
    one is shown to the user, however it is written."""
    rules = (allow("cat *"), allow("pytest *"))
    for line in (
        "cat ~/.ssh/id_ed25519",
        "cat ../.ssh/id_ed25519",
        "cat ~/.ss*/id*",  # a pattern that expands to it
        "pytest --key=~/.ssh/id_ed25519",
        "cd ~ && cat .ssh/id_ed25519",
        "cat ~/.local/share/meitapo/settings.json",
        "cat ~root/.bashrc",
        f"cat {home}/.ssh/id_ed25519",
    ):
        found = verdict(home, line, *rules)
        assert found.decision == "ask" and found.suggest == (), line
    assert verdict(home, "cat .s*", *rules, cwd="").decision == "ask"  # in home: .ssh matches


def test_a_deny_rule_refuses_any_part_and_wins(home: Path):
    rules = (allow("rm *"), deny("rm *"), allow("pytest *"))
    assert verdict(home, "pytest && rm -rf build", *rules).decision == "deny"
    assert verdict(home, "echo $(x); rm -rf build", deny("rm *")).rules == ("rm *",)  # not read, still refused
    assert verdict(home, "FOO=1 rm -rf build", deny("rm *")).decision == "deny"
    assert verdict(home, 'echo "a; rm x"', deny("rm *")).decision == "ask"  # words in quotes are text
    assert verdict(home, "git push --force", deny("git push *")).decision == "deny"
    assert verdict(home, "git pull", deny("git push *")).decision == "ask"


def test_a_rule_for_a_folder_counts_only_there(home: Path):
    rule = allow("pytest *", folder=str(home / "project"))
    assert verdict(home, "pytest", rule).decision == "allow"
    assert verdict(home, "pytest", rule, cwd="other").decision == "ask"
    assert verdict(home, "cd ../other && pytest", rule).decision == "ask"  # where it runs, after cd
    assert verdict(home, "cd - && pytest", rule).decision == "ask"


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ("pytest -q tests/x.py", "pytest *"),
        ("npm run build", "npm run build *"),
        ("git status --short", "git status *"),
        ("ls -la", "ls *"),
        ("python3 -m pytest -q", "python3 -m pytest *"),
        ("python3 report.py items.csv", "python3 report.py *"),
        (".venv/bin/pytest -x", ".venv/bin/pytest *"),
        ("cargo test --release", "cargo test *"),
        ("bash -c 'ls'", None),  # the code is in the words
        ("node -e 'x'", None),
        ("node", None),  # `node *` would allow node -e
        ("sudo apt install x", None),
        ("eval ls", None),
    ],
)
def test_the_rule_offered_keeps_the_command_and_its_subcommands(line: str, rule: str | None):
    import shlex

    assert suggestion(shlex.split(line)) == rule


def test_on_windows_the_line_is_read_as_cmd_reads_it(home: Path, monkeypatch: pytest.MonkeyPatch):
    """cmd: a backslash is a path's, a single quote quotes nothing, %VAR% expands."""
    from meitapo.agent import permissions

    monkeypatch.setattr(permissions, "_POSIX", False)
    rules = (allow("type *"), allow("echo *"))
    assert verdict(home, r"type src\app.py", *rules).decision == "allow"
    assert permissions._lex(r'type "C:\a b\x.py" & dir') == [["type", r"C:\a b\x.py"], ["dir"]]  # paths kept
    for line in ("echo 'x & del y'", "type %USERPROFILE%\\.ssh\\id", "echo !X!", "echo a^&del b"):
        found = verdict(home, line, *rules)
        assert found.decision == "ask" and found.suggest == (), line


def test_a_command_waiting_is_offered_the_rules_its_parts_lack(home: Path):
    assert verdict(home, "cd src && pytest -q && npm test", allow("npm test *")).suggest == ("pytest *",)
    assert verdict(home, "pytest && sudo rm x").suggest == ()  # no rule may allow all of it


def test_a_pattern_is_one_simple_command():
    assert pattern_error("pytest *") is None
    assert pattern_error("git status") is None
    for bad in ("", "  ", "a && b", "a | b", "echo $X", "a > f", "*", "* x", "a * b", "x" * 301):
        assert pattern_error(bad) is not None, bad


def test_rules_kept_twice_are_one_and_a_new_effect_replaces_the_old():
    kept = with_rules([allow("pytest *"), allow("ls *")], [allow(" pytest * "), deny("ls *"), allow("ls *", "/x")])
    assert [(r.pattern, r.effect, r.folder) for r in kept] == [
        ("pytest *", "allow", ""),
        ("ls *", "deny", ""),
        ("ls *", "allow", "/x"),
    ]


# -- in a task: the rules decide before the user is asked ------------------------------

import json  # noqa: E402

from scripted import call, run_task, sse, words  # noqa: E402

DONE = json.dumps({"waits": False, "goes_on": False, "options": []})


def _commands(chat):
    return [c for m in chat.messages for c in m.tool_calls if c.name == "run_command"]


def _task(home: Path, tmp_path: Path, command: str, rules: list[CommandRule], decide: str = "reject"):
    step = call("run_command", {"command": command, "cwd": "~/project"})
    return run_task(
        home, tmp_path, "Запусти.", [sse(step), words("Готово.")], guided=[DONE], trusted=(), decide=decide,
        rules=rules,
    )  # fmt: skip


def test_an_allowed_command_runs_without_asking(home: Path, tmp_path: Path):
    """The user would reject it (decide="reject"), but their rule allows it: never asked."""
    chat, _ = _task(home, tmp_path, "touch made && ls", [allow("touch *"), allow("ls *")])
    ran = _commands(chat)[0]
    assert (home / "project" / "made").exists()
    assert ran.status == "done" and ran.command.rules == ["touch *", "ls *"] and ran.command.suggest == []


def test_a_forbidden_command_is_never_run_and_the_model_is_told_why(home: Path, tmp_path: Path):
    chat, model = _task(home, tmp_path, "touch made", [deny("touch *")], decide="approve")
    refused = _commands(chat)[0]
    assert not (home / "project" / "made").exists()
    assert refused.status == "rejected" and refused.command.status == "rejected" and refused.command.rules == ["touch *"]
    sent = model.stepped[1]["messages"][-1]["content"]
    assert "the user's rule `touch *` forbids this command" in sent and "again" not in sent


def test_always_allow_keeps_the_rule_for_the_folder_and_runs(home: Path, tmp_path: Path):
    rules: list[CommandRule] = []
    chat, _ = _task(home, tmp_path, "touch -c made && touch made", rules, decide="rule")
    ran = _commands(chat)[0]
    assert (home / "project" / "made").exists() and ran.status == "done"
    # `touch made *` for the second part (`made` may be a subcommand), covered by `touch *`.
    assert rules == [CommandRule(pattern="touch *", effect="allow", folder=str(home / "project"))]
    assert ran.command.rules == ["touch *"] and ran.command.suggest == []
    again, _ = _task(home, tmp_path / "again", "touch -a other", rules)  # now without asking
    assert _commands(again)[0].status == "done" and (home / "project" / "other").exists()


def test_a_command_no_rule_allows_is_still_asked(home: Path, tmp_path: Path):
    chat, _ = _task(home, tmp_path, "touch made > log", [allow("touch *")])  # writes a file: asked
    refused = _commands(chat)[0]
    assert refused.status == "rejected" and not (home / "project" / "made").exists()
    assert refused.output == "The user did not allow this command."
