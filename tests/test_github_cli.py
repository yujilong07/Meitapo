"""The gh program's answers and the calls Meitapo makes with it, through a fake runner: the
parsers, the probe that never raises, and the issue call whose body goes in on stdin."""

from __future__ import annotations

import subprocess
import sys

import pytest

from meitapo.errors import Refusal
from meitapo.github import cli

BINARY = "/usr/bin/gh"
URL = "https://github.com/owner/repo/issues/12"


def done(code: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=out, stderr=err)


def test_the_version_is_read_from_the_first_line_gh_prints():
    assert cli.parse_version("gh version 2.107.0 (2026-12-10)\nhttps://github.com/cli/cli/releases/tag/v2.107.0\n") == "2.107.0"
    assert cli.parse_version("something else") == ""  # fmt: skip


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("https://github.com/owner/repo.git\n", "owner/repo"),
        ("https://github.com/owner/repo", "owner/repo"),
        ("https://user@github.com/owner/repo.git", "owner/repo"),
        ("git@github.com:owner/repo.git", "owner/repo"),
        ("ssh://git@github.com/owner/repo.git", "owner/repo"),
        ("ssh://git@github.com:22/owner/repo", "owner/repo"),
        ("https://github.com/owner/my.repo-2", "owner/my.repo-2"),
        ("https://gitlab.com/owner/repo.git", None),
        ("https://github.com.example.com/owner/repo.git", None),
        ("https://github.com/owner", None),
        ("https://github.com/owner/repo/tree/main", None),
        ("/home/someone/repo.git", None),
        ("", None),
    ],
)
def test_only_a_github_remote_gives_a_repository(url: str, repo: str | None):
    assert cli.parse_remote(url) == repo


class Answers:
    """A runner that answers each gh call from a table keyed by the arguments after the program."""

    def __init__(self, answers: dict[tuple[str, ...], subprocess.CompletedProcess[str] | Exception]) -> None:
        self.answers = answers
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), stdin))
        answer = self.answers[tuple(argv[1:])]
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_a_logged_in_gh_is_probed_for_its_version_and_login():
    runner = Answers({("--version",): done(0, "gh version 2.107.0 (x)\n"), ("auth", "status"): done(0)})
    assert cli.probe(BINARY, runner) == cli.Probe(version="2.107.0", logged_in=True)


def test_a_gh_that_is_not_logged_in_says_so_with_exit_code_one():
    runner = Answers({("--version",): done(0, "gh version 2.107.0 (x)\n"), ("auth", "status"): done(1)})
    assert cli.probe(BINARY, runner).logged_in is False


def test_a_gh_that_gives_no_clear_answer_is_unknown_not_an_error():
    runner = Answers({("--version",): done(2, ""), ("auth", "status"): done(4)})
    assert cli.probe(BINARY, runner) == cli.Probe(version="", logged_in=None)


def test_a_program_that_cannot_start_or_hangs_is_unknown_and_probing_never_raises():
    runner = Answers({
        ("--version",): FileNotFoundError("no gh"),
        ("auth", "status"): subprocess.TimeoutExpired(cmd="gh", timeout=20),
    })  # fmt: skip
    assert cli.probe(BINARY, runner) == cli.Probe(version="", logged_in=None)


def test_the_issue_goes_to_the_repository_with_its_body_on_stdin_and_its_address_comes_back():
    runner = Answers({
        ("issue", "create", "--repo=owner/repo", "--title=Fix login", "--body-file=-"):
            done(0, "Creating issue in owner/repo\n\n" + URL + "\n"),
    })  # fmt: skip
    address = cli.create_issue(BINARY, "owner/repo", "Fix login", "## Steps\n- one", runner)
    assert address == URL
    assert runner.calls == [([BINARY, "issue", "create", "--repo=owner/repo", "--title=Fix login", "--body-file=-"], "## Steps\n- one")]


def test_a_title_that_starts_with_a_dash_is_still_the_title():
    argv_seen: list[list[str]] = []

    def runner(argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        argv_seen.append(argv)
        return done(0, URL + "\n")

    cli.create_issue(BINARY, "owner/repo", "--help me", "", runner)
    assert "--title=--help me" in argv_seen[0]


def test_a_failed_issue_says_what_gh_said():
    runner = Answers({
        ("issue", "create", "--repo=owner/repo", "--title=T", "--body-file=-"):
            done(1, "", "GraphQL: Could not resolve to a Repository\n"),
    })  # fmt: skip
    with pytest.raises(Refusal) as refused:
        cli.create_issue(BINARY, "owner/repo", "T", "", runner)
    assert refused.value.code == "github.failed"
    assert refused.value.params["detail"] == "GraphQL: Could not resolve to a Repository"


def test_an_answer_without_an_issue_address_is_a_failure():
    runner = Answers({("issue", "create", "--repo=owner/repo", "--title=T", "--body-file=-"): done(0, "ok\n")})
    with pytest.raises(Refusal) as refused:
        cli.create_issue(BINARY, "owner/repo", "T", "", runner)
    assert refused.value.code == "github.failed"


def test_a_program_that_cannot_run_is_a_failure_with_its_reason():
    runner = Answers({("issue", "create", "--repo=owner/repo", "--title=T", "--body-file=-"): OSError("denied")})
    with pytest.raises(Refusal) as refused:
        cli.create_issue(BINARY, "owner/repo", "T", "", runner)
    assert refused.value.code == "github.failed"


def test_the_runner_passes_its_input_and_turns_prompts_off():
    code = "import os, sys; sys.stdout.write(sys.stdin.read() + os.environ['GH_PROMPT_DISABLED'])"
    assert cli.run([sys.executable, "-c", code], "body", 30).stdout == "body1"
