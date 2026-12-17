"""The user's command rules (agent/permissions.py): a rule is the user's approval given in
advance, so a command runs without asking only when the app can read all of it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from meitapo.app.chat import _not_allowed
from meitapo.agent.permissions import CommandRule, judge, pattern_error, suggestion, with_rules
from meitapo.agent.workspace import Policy


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project" / "src").mkdir(parents=True)
    (home / "other").mkdir()
    (home / ".ssh").mkdir()
    (home / ".ssh" / "id_ed25519").write_text("PRIVATE KEY")
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home.resolve()


def verdict(home: Path, command: str, *rules: CommandRule, cwd: str = "project"):
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    return judge(command, home / cwd, rules, home=home, reachable=policy.reachable, encloses=policy.encloses)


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
        ("rm build", "rm build"),  # `rm build *` would allow `rm build -rf ~`
        ("touch a.txt", "touch a.txt"),
        ("make", "make"),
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


def test_a_redirection_to_a_stream_is_only_a_stream(home: Path):
    """`>&2file` is not `>&2` and a word: bash writes the file `2file`."""
    assert verdict(home, "pytest >&2file", allow("pytest *")).decision == "ask"
    assert verdict(home, "pytest >&1/../x", allow("pytest *")).decision == "ask"
    assert verdict(home, "pytest >&2 && pytest 2>&1;", allow("pytest *")).decision == "allow"


def test_a_secret_after_an_equals_sign_or_colon_is_seen(home: Path):
    """Bash expands `~` after `=` in a word that looks like an assignment, and after `:`."""
    for line, rule in (
        ("dd if=~/.ssh/id_ed25519 of=out", "dd *"),
        ("make KEY=~/.ssh/id_ed25519", "make *"),
        ("make P=a:~/.ssh/id_ed25519", "make *"),
        (f"dd if={home}/.ssh/id_ed25519", "dd *"),
    ):
        assert verdict(home, line, allow(rule)).decision == "ask", line


@pytest.mark.parametrize(
    "line",
    [
        "/bin/rm -rf build",  # the program however it is named
        "RM.EXE build",
        "command rm build",  # past wrappers and shell keywords
        "time rm build",
        "sudo -u root rm build",
        "find . | xargs rm",
        "if true; then rm build; fi",
        "FOO+=1 rm build",
        "bash -c 'rm -rf build'",  # into the code a shell is given
        "sh -c 'echo $X; rm build'",
    ],
)
def test_a_deny_rule_is_not_got_round(home: Path, line: str):
    assert verdict(home, line, deny("rm *")).decision == "deny"


def test_a_deny_rule_looks_past_options_between_its_words(home: Path):
    assert verdict(home, "git -C . push origin", deny("git push *")).decision == "deny"
    assert verdict(home, "git -C . status", deny("git push *")).decision == "ask"


def test_a_rule_a_deny_rule_covers_is_never_offered(home: Path):
    """`git push` alone is forbidden; `git push --dry-run` is not, but its rule `git push *`
    would allow `git push` too."""
    found = verdict(home, "git push --dry-run", deny("git push"))
    assert found.decision == "ask" and found.suggest == ()


def test_a_failed_cd_keeps_the_folder_it_was_in(home: Path):
    rule = allow("make *", folder=str(home / "project"))
    assert verdict(home, "cd nope; make", rule).decision == "ask"  # make would run in ~/project... or not
    assert verdict(home, "cd src && make", rule).decision == "allow"


@pytest.mark.parametrize(
    ("line", "rule"),
    [
        ("git -C proj status", "git -C proj status"),  # `git *` would allow git -c alias.x=!cmd
        ("npm --prefix frontend run check", "npm --prefix frontend run check"),
        ("rm -rf build", "rm -rf build"),
        ("python3.12 x.py", "python3.12 x.py *"),
        ("python3.12 -c 'x'", None),
        ("py.exe x.py", "py.exe x.py *"),
        ("go run main.go", "go run main.go *"),
        ("uv run pytest -q", "uv run pytest *"),
        ("find . -name x", "find . -name x"),  # its words can hold code: only the exact command
        ("awk '{print}' f", "awk '{print}' f"),
        ("time pytest", None),
    ],
)
def test_an_offered_rule_never_allows_more_code_than_the_command(line: str, rule: str | None):
    import shlex

    assert suggestion(shlex.split(line)) == rule


def test_on_windows_an_offered_rule_reads_back(monkeypatch: pytest.MonkeyPatch):
    from meitapo.agent import permissions

    monkeypatch.setattr(permissions, "_POSIX", False)
    assert suggestion([r"C:\venv\Scripts\pytest.exe", "tests"]) == r"C:\venv\Scripts\pytest.exe *"
    spaced = suggestion([r"C:\My Tools\make.exe", "all"])
    assert spaced == r'"C:\My Tools\make.exe" all *' and pattern_error(spaced) is None


def test_a_command_waiting_is_offered_the_rules_its_parts_lack(home: Path):
    found = verdict(home, "cd src && pytest -q && npm test", allow("npm test *"))
    assert found.suggest == ("pytest *",) and found.places == (home / "project" / "src",)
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


def _task(
    home: Path, tmp_path: Path, command: str, rules: list[CommandRule], decide: str = "reject", cwd: str = "~/project"
):
    step = call("run_command", {"command": command, "cwd": cwd})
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
    assert ran.approved == "" and ran.command.seconds is not None  # the rule said so, not the user


def test_a_forbidden_command_is_never_run_and_the_model_is_told_why(home: Path, tmp_path: Path):
    chat, model = _task(home, tmp_path, "touch made", [deny("touch *")], decide="approve")
    refused = _commands(chat)[0]
    assert not (home / "project" / "made").exists()
    assert refused.status == "rejected" and refused.command.status == "rejected" and refused.command.rules == ["touch *"]
    sent = model.stepped[1]["messages"][-1]["content"]
    assert "the user's rule `touch *` forbids this command" in sent and "again" not in sent


def test_always_allow_keeps_the_rule_for_the_folder_and_runs(home: Path, tmp_path: Path):
    rules: list[CommandRule] = []
    chat, _ = _task(home, tmp_path, "touch made.txt && ls", rules, decide="rule")
    ran = _commands(chat)[0]
    assert (home / "project" / "made.txt").exists() and ran.status == "done"
    folder = str(home / "project")
    assert rules == [CommandRule(pattern="touch made.txt", folder=folder), CommandRule(pattern="ls *", folder=folder)]
    assert ran.command.rules == ["touch made.txt", "ls *"] and ran.command.suggest == []
    assert ran.approved == "always"
    (home / "project" / "made.txt").unlink()
    again, _ = _task(home, tmp_path / "again", "touch made.txt && ls -la", rules)  # now without asking
    assert _commands(again)[0].status == "done" and (home / "project" / "made.txt").exists()


def test_a_command_no_rule_allows_is_still_asked(home: Path, tmp_path: Path):
    chat, _ = _task(home, tmp_path, "touch made > log", [allow("touch *")])  # writes a file: asked
    refused = _commands(chat)[0]
    assert refused.status == "rejected" and not (home / "project" / "made").exists()
    assert refused.output == _not_allowed("this command")


# In the sandboxed run (MEITAPO_TESTS_SANDBOXED=1) a home under /tmp is hidden beside the
# project: the sandbox's /tmp is private (agent/sandbox.py). Production homes are never there.
@pytest.mark.skipif(os.environ.get("MEITAPO_TESTS_SANDBOXED") == "1", reason="home under /tmp is hidden in a sandbox")
def test_always_allow_keeps_each_rule_for_where_its_part_ran(home: Path, tmp_path: Path):
    rules: list[CommandRule] = []
    _task(home, tmp_path, "cd ../other && ls", rules, decide="rule")
    assert rules == [CommandRule(pattern="ls *", effect="allow", folder=str(home / "other"))]
    again, _ = _task(home, tmp_path / "again", "cd ../other && ls -a", rules)
    assert _commands(again)[0].status == "done"


def test_a_running_command_is_shown_with_its_output_so_far(home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Every action is seen as it happens (decision 46): a long command's output reaches the
    window while it runs, and the card keeps who allowed it and how long it took."""
    from meitapo.app.events import EventBus

    shown: list[str] = []
    publish = EventBus.publish

    def watch(self: EventBus, kind: str, **data):
        for c in data.get("message", {}).get("tool_calls", []) if kind == "message" else []:
            if c["command"] and c["command"]["status"] == "running" and c["command"]["output"]:
                shown.append(c["command"]["output"])
        return publish(self, kind, **data)

    monkeypatch.setattr(EventBus, "publish", watch)
    chat, _ = _task(home, tmp_path, "echo one; sleep 0.8; echo two", [], decide="approve")
    ran = _commands(chat)[0]
    assert ran.approved == "once" and ran.command.output.split() == ["one", "two"] and ran.command.seconds >= 0.7
    assert shown and shown[0].split() == ["one"]


# -- the second review ------------------------------------------------------------------


def test_a_cd_counts_only_when_it_surely_runs_before(home: Path):
    """`cd x & y` runs cd in the background, `cd x | y` in a subshell, `a || cd x; y` may
    skip it: y runs where the line started."""
    rule = allow("ls *", folder=str(home / "project"))
    for line in ("cd ~/project & ls", "cd ~/project | ls", "ls || cd ~/project; ls"):
        assert verdict(home, line, rule, cwd="other").decision == "ask", line
    assert verdict(home, "cd ~/project && ls; ls", rule, cwd="other").decision == "allow"
    assert verdict(home, "cd ~/project\nls", rule, cwd="other").decision == "allow"


def test_a_runner_inside_a_runner_is_judged_as_a_runner():
    import shlex

    assert suggestion(shlex.split("uv run python report.py")) == "uv run python report.py *"
    assert suggestion(shlex.split("uv run python -c 'x'")) is None
    assert suggestion(shlex.split("npx vite build")) == "npx vite build"  # vite is no known tool: exact
    assert suggestion(shlex.split("npx pytest -q")) == "npx pytest *"


def test_on_windows_a_slash_switch_is_an_option_and_cmd_c_is_looked_into(home: Path, monkeypatch: pytest.MonkeyPatch):
    from meitapo.agent import permissions

    monkeypatch.setattr(permissions, "_POSIX", False)
    assert suggestion(["cmd", "/c", "del", "x"]) is None  # `cmd /c *` would allow every command
    assert verdict(home, "cmd /c del x", deny("del *")).decision == "deny"
    assert verdict(home, "npm.cmd install", deny("npm *")).decision == "deny"  # a .cmd shim is npm


@pytest.mark.parametrize("line", ["bash -lc 'rm -rf x'", "sh -ec 'rm x'", "{ rm -rf x; }", "r[m] -rf x", "'r'm x"])
def test_a_deny_rule_sees_through_spellings(home: Path, line: str):
    assert verdict(home, line, deny("rm *")).decision == "deny"


def test_a_program_named_by_a_pattern_is_never_allowed_or_offered(home: Path):
    found = verdict(home, "l[s] -la", allow("ls *"))
    assert found.decision == "ask" and found.suggest == ()


def test_a_cd_in_an_unread_line_still_counts_for_a_folder_deny_rule(home: Path):
    rule = deny("rm *", folder=str(home / "project"))
    assert verdict(home, "cd ~/project; echo $X; rm x", rule, cwd="other").decision == "deny"


def test_an_exact_offer_is_not_dropped_for_another_exact_one(home: Path):
    found = verdict(home, "git -C src && git -C src status")
    assert set(found.suggest) == {"git -C src", "git -C src status"}


def test_a_rule_never_covers_a_folder_that_holds_a_secret(home: Path):
    """`grep -r key ~` reads ~/.ssh; `ls ..` from a project lists the home folder."""
    rules = (allow("grep *"), allow("ls *"))
    for line in ("grep -r key ~", "grep -r key ..", "ls ~/.local", "ls ..", "grep -r key /"):
        assert verdict(home, line, *rules).decision == "ask", line
    assert verdict(home, "grep -r key", *rules, cwd="").decision == "ask"  # run in the home folder
    assert verdict(home, "grep -r key src", *rules).decision == "allow"


def test_a_rule_kept_outside_the_home_folder_counts_only_there(home: Path, tmp_path: Path):
    """Approved in /tmp/scratch, `ls *` must not count in every project."""
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    rules: list[CommandRule] = []
    _task(home, tmp_path / "a", "ls", rules, decide="rule", cwd=str(scratch))
    assert rules == [CommandRule(pattern="ls *", folder=str(scratch.resolve()))]
