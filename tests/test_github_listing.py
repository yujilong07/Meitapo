"""The repository's pull requests as the git history draws them: parsed from gh's answer, and read with a gh
that is already here (looking never installs one). gh is scripted."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.github import GithubService
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.errors import Refusal
from meitapo.github import listing

OPEN = {
    "number": 12, "title": "Add discounts", "state": "OPEN", "isDraft": False, "author": {"login": "ann"},
    "baseRefName": "main", "headRefName": "discounts", "headRefOid": "a" * 40, "mergeCommit": None,
    "url": "https://github.com/owner/repo/pull/12", "reviewDecision": "APPROVED", "body": "Ten percent.",
    "statusCheckRollup": [
        {"name": "tests", "status": "COMPLETED", "conclusion": "SUCCESS"},
        {"name": "lint", "status": "COMPLETED", "conclusion": "FAILURE"},
        {"context": "deploy", "state": "PENDING"},
    ],
}  # fmt: skip
MERGED = {
    **OPEN, "number": 11, "title": "Raise the price", "state": "MERGED", "headRefName": "price",
    "headRefOid": "b" * 40, "mergeCommit": {"oid": "c" * 40}, "reviewDecision": "", "statusCheckRollup": [],
    "url": "https://github.com/owner/repo/pull/11",
}  # fmt: skip


def done(code: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=out, stderr=err)


class Gh:
    def __init__(
        self, answer: subprocess.CompletedProcess[str] | None = None, remote: str = "git@github.com:owner/repo.git",
        still_open: subprocess.CompletedProcess[str] | None = None,
    ) -> None:  # fmt: skip
        self.answer = answer or done(0, json.dumps([OPEN, MERGED]))
        self.still_open = still_open  # what `--state=open` answers; None: as the others
        self.remote = remote
        self.asked: list[list[str]] = []

    def __call__(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return done(0, self.remote + "\n") if self.remote else done(2, "", "no such remote")
        self.asked.append(argv)
        return self.still_open if self.still_open and "--state=open" in argv else self.answer


@pytest.fixture
def system_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else None)


def service(tmp_path: Path, gh: Gh) -> GithubService:
    return GithubService(runner=gh, root=tmp_path / "tools" / "gh", platform=("linux", "amd64"))


def test_a_pull_request_is_read_with_where_it_is():
    first, second = listing.parse_list(json.dumps([OPEN, MERGED]))
    assert (first.number, first.state, first.author, first.base, first.branch) == (12, "open", "ann", "main", "discounts")
    assert (first.head, first.merge, first.review) == ("a" * 40, "", "approved")
    assert (first.ok, first.pending, first.failed) == (1, 1, ("lint",))
    assert (second.state, second.merge, second.review) == ("merged", "c" * 40, "")


def test_a_draft_a_closed_one_and_what_cannot_be_read():
    listed = listing.parse_list(
        json.dumps([
            {**OPEN, "isDraft": True},
            {**OPEN, "state": "CLOSED", "author": None, "url": "javascript:alert(1)", "body": "x" * 9000},
            "junk",
            {"title": "no number"},
        ])
    )  # fmt: skip
    assert [p.state for p in listed] == ["draft", "closed"]
    assert (listed[1].author, listed[1].url) == ("", "")  # only a github.com page is offered to open
    assert len(listed[1].body) <= listing.BODY_LENGTH


@pytest.mark.parametrize("text", ["", "{}", "null", "<html>"])
def test_an_answer_that_is_no_list_is_a_refusal(text: str):
    with pytest.raises(Refusal) as refused:
        listing.parse_list(text)
    assert refused.value.code == "github.failed"


def test_the_list_is_asked_of_the_projects_repository(system_gh, tmp_path: Path):
    gh = Gh()
    repo, listed = service(tmp_path, gh).pulls(tmp_path)
    assert repo == "owner/repo" and [p.number for p in listed] == [12, 11]
    assert [a[:5] for a in gh.asked] == [  # the list only: no login probe
        ["/usr/bin/gh", "pr", "list", "--repo=owner/repo", f"--state={state}"] for state in ("open", "all")
    ]


def test_an_old_open_one_is_not_lost_behind_newer_ones(system_gh, tmp_path: Path):
    """The newest of all states may leave out one that is still open."""
    old = {**OPEN, "number": 2}
    gh = Gh(done(0, json.dumps([OPEN | {"state": "MERGED"}, MERGED])), still_open=done(0, json.dumps([old])))
    listed = service(tmp_path, gh).pulls(tmp_path)[1]
    assert [(p.number, p.state) for p in listed] == [(12, "merged"), (11, "merged"), (2, "open")]


def test_one_from_a_fork_is_said_to_be():
    """A plain `git fetch` does not bring its commits."""
    listed = listing.parse_list(json.dumps([{**OPEN, "isCrossRepository": True}, MERGED]))
    assert [p.fork for p in listed] == [True, False]


@pytest.mark.parametrize(
    "answer, code",
    [
        (done(1, err="To get started with GitHub CLI, please run:  gh auth login"), "github.not_logged_in"),
        (done(1, err="could not resolve to a Repository"), "github.failed"),
    ],
    ids=["not logged in", "gh failed"],
)
def test_why_there_is_no_list_is_said(system_gh, tmp_path: Path, answer: subprocess.CompletedProcess[str], code: str):
    with pytest.raises(Refusal) as refused:
        service(tmp_path, Gh(answer)).pulls(tmp_path)
    assert refused.value.code == code


def test_looking_never_installs_gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(shutil, "which", lambda name: None)
    gh = Gh()
    with pytest.raises(Refusal) as refused:
        service(tmp_path, gh).pulls(tmp_path)  # a download would need the network, and fail otherwise
    assert refused.value.code == "github.no_gh" and not gh.asked and not (tmp_path / "tools").exists()


def test_the_list_through_the_api(system_gh, tmp_path: Path):
    repo = tmp_path / "proj"
    repo.mkdir()
    for args in (("init", "-q"), ("commit", "-q", "--allow-empty", "-m", "Start")):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=a", "-c", "user.email=a@b", *args], check=True)
    local = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    bus = EventBus()
    chats = ChatService(
        bus, lambda: None, root=tmp_path / "chats", policy=lambda: Policy(home=tmp_path),
        changes=ChangeLog(tmp_path / "changes"), language="English",
    )  # fmt: skip
    pid = chats.new_project(str(tmp_path / "proj"), "Proj").id
    gh = Gh(done(0, json.dumps([{**OPEN, "headRefOid": local}, MERGED])))
    ctx = AppContext(
        bus=bus, runtime=ModelRuntime(bus), chats=chats, token="secret", port=8765, static_dir=tmp_path / "static",
        settings_path=tmp_path / "settings.json", github=service(tmp_path, gh),
    )  # fmt: skip
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(create_app(ctx), base_url="http://127.0.0.1:8765") as client:
        found = client.get(f"/api/projects/{pid}/pulls", headers=headers).json()
        assert found["repo"] == "owner/repo" and found["pulls"][0]["head"] == local
        assert found["here"] == [local]  # the other one's commits are not fetched
        gh.remote = ""
        answer = client.get(f"/api/projects/{pid}/pulls", headers=headers)
        assert (answer.status_code, answer.json()["code"]) == (409, "github.no_remote")
        assert client.get("/api/projects/nothing/pulls", headers=headers).status_code == 404
