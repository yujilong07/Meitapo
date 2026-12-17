"""Merging a pull request once it is ready (github/merge.py, app/pulls.py, decision 99). GitHub is a fake
gh that answers `pr view` with a state the test sets and records every call, so what is asked of it is
pinned exactly; the list is kept in a real file. No network, no real gh."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from meitapo.app.events import EventBus
from meitapo.app.pulls import FAIL_LIMIT, MAX_LISTED, PullWatcher
from meitapo.errors import Refusal
from meitapo.github import merge

HEAD = "a" * 40
OTHER = "b" * 40
URL = "https://github.com/owner/repo/pull/7"


def run(name: str, status: str = "COMPLETED", conclusion: str = "SUCCESS") -> dict[str, str]:
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion}


def context(name: str, state: str) -> dict[str, str]:
    return {"__typename": "StatusContext", "context": name, "state": state}


def view_json(
    *, state: str = "OPEN", draft: bool = False, mergeable: str = "MERGEABLE", merge_state: str = "CLEAN",
    review: str = "", head: str = HEAD, checks: list[dict[str, str]] | None = None,
) -> dict[str, Any]:  # fmt: skip
    return {
        "state": state, "isDraft": draft, "mergeable": mergeable, "mergeStateStatus": merge_state,
        "reviewDecision": review, "headRefOid": head,
        "statusCheckRollup": [run("build")] if checks is None else checks,
    }  # fmt: skip


def parsed(**kwargs: Any) -> merge.PullView:
    view = merge.parse_view(json.dumps(view_json(**kwargs)))
    assert view is not None
    return view


# -- reading what gh says ----------------------------------------------------------------------


def test_a_pull_request_as_gh_prints_it_is_read_field_by_field():
    view = parsed(checks=[run("build"), run("lint", "IN_PROGRESS", ""), context("ci/legacy", "SUCCESS")], review="APPROVED")
    assert (view.state, view.draft, view.mergeable, view.merge_state, view.review, view.head) == (
        "OPEN", False, "MERGEABLE", "CLEAN", "APPROVED", HEAD,
    )  # fmt: skip
    assert (view.checks.ok, view.checks.pending, view.checks.failed) == (2, 1, ())


@pytest.mark.parametrize("conclusion", ["SUCCESS", "NEUTRAL", "SKIPPED", "success"])
def test_a_finished_check_that_passed_or_was_not_needed_is_green(conclusion: str):
    assert parsed(checks=[run("a", "COMPLETED", conclusion)]).checks.ok == 1


@pytest.mark.parametrize("status", ["QUEUED", "IN_PROGRESS", "WAITING", "PENDING", "REQUESTED", ""])
def test_a_check_that_has_not_finished_is_pending(status: str):
    assert parsed(checks=[run("a", status, "")]).checks.pending == 1


@pytest.mark.parametrize(
    "conclusion", ["FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STALE", "STARTUP_FAILURE", "", "SOMETHING_NEW"]
)
def test_a_finished_check_that_did_not_pass_or_is_not_known_is_never_green(conclusion: str):
    view = parsed(checks=[run("a", "COMPLETED", conclusion)])
    assert (view.checks.ok, view.checks.failed) == (0, ("a",))


@pytest.mark.parametrize(("state", "kind"), [("SUCCESS", "ok"), ("PENDING", "pending"), ("EXPECTED", "pending"),
                                              ("FAILURE", "failed"), ("ERROR", "failed"), ("", "failed")])  # fmt: skip
def test_a_commit_status_is_read_by_its_state(state: str, kind: str):
    checks = parsed(checks=[context("ci", state)]).checks
    assert {"ok": checks.ok, "pending": checks.pending, "failed": len(checks.failed)}[kind] == 1


def test_a_check_that_is_not_an_object_is_not_green():
    view = merge.parse_view(json.dumps(view_json() | {"statusCheckRollup": ["x", None]}))
    assert view is not None and view.checks.failed == ("?", "?")


@pytest.mark.parametrize("text", ["", "not json", "[]", "null", '{"isDraft": false}', '{"state": 3}'])
def test_an_answer_that_is_not_a_pull_request_is_not_read(text: str):
    assert merge.parse_view(text) is None


def test_no_checks_at_all_is_read_as_none_not_as_green():
    assert parsed(checks=[]).checks.total == 0
    assert merge.parse_view(json.dumps(view_json() | {"statusCheckRollup": None})).checks.total == 0  # type: ignore[union-attr]


# -- the judgement -----------------------------------------------------------------------------


def verdict(approved: str = HEAD, age: float = 600.0, **kwargs: Any) -> merge.Verdict:
    return merge.judge(parsed(**kwargs), approved, age)


def test_a_green_pull_request_on_the_approved_commit_is_merged():
    assert verdict() == merge.Verdict("merge", "watching")
    assert verdict(review="APPROVED").action == "merge"
    assert verdict(merge_state="HAS_HOOKS").action == "merge"


@pytest.mark.parametrize(
    ("kwargs", "state"),
    [
        ({"state": "MERGED"}, "merged"),
        ({"state": "CLOSED"}, "closed"),
        ({"head": OTHER}, "head_changed"),
        ({"checks": [run("a"), run("b", conclusion="FAILURE")]}, "checks_failed"),
        ({"review": "CHANGES_REQUESTED"}, "changes_requested"),
        ({"mergeable": "CONFLICTING", "merge_state": "DIRTY"}, "conflict"),
        ({"merge_state": "DIRTY"}, "conflict"),
        ({"merge_state": "BEHIND"}, "behind"),
        ({"checks": []}, "no_checks"),
    ],
)
def test_what_is_wrong_is_a_stop_that_says_what(kwargs: dict[str, Any], state: str):
    assert verdict(**kwargs) == merge.Verdict("stop", state, detail=verdict(**kwargs).detail)


@pytest.mark.parametrize(
    ("kwargs", "why"),
    [
        ({"draft": True}, "draft"),
        ({"checks": [run("a"), run("b", "IN_PROGRESS", "")]}, "checks"),
        ({"review": "REVIEW_REQUIRED"}, "review"),
        ({"merge_state": "BLOCKED"}, "blocked"),
        ({"mergeable": "UNKNOWN"}, "unknown"),
        ({"merge_state": "UNKNOWN"}, "unknown"),
    ],
)
def test_what_may_still_come_right_is_a_wait_that_says_what_for(kwargs: dict[str, Any], why: str):
    assert verdict(**kwargs) == merge.Verdict("wait", "watching", waiting=why)  # type: ignore[arg-type]


def test_the_failed_checks_are_named_up_to_three():
    checks = [run(name, conclusion="FAILURE") for name in ("a", "b", "c", "d")]
    assert verdict(checks=checks).detail == "a, b, c"


def test_a_merge_that_was_made_is_not_judged_by_the_commit_the_branch_holds_now():
    assert verdict(state="MERGED", head=OTHER).state == "merged"


def test_a_failed_check_wins_over_a_running_one():
    assert verdict(checks=[run("a", "IN_PROGRESS", ""), run("b", conclusion="FAILURE")]).state == "checks_failed"


def test_nothing_reported_is_waited_for_until_the_grace_is_over_and_then_is_a_stop_not_green():
    assert verdict(age=10, checks=[]) == merge.Verdict("wait", "watching", waiting="checks")
    assert verdict(age=merge.CHECKS_GRACE + 1, checks=[]).state == "no_checks"


def test_a_wait_that_never_ends_is_given_up_and_a_ready_one_is_merged_however_old():
    old = merge.WATCH_LIMIT + 1
    assert verdict(age=old, review="REVIEW_REQUIRED") == merge.Verdict("stop", "gave_up", waiting="review")
    assert verdict(age=old).action == "merge"  # the app was closed for a week: it is ready now, so it is merged
    assert verdict(age=merge.WATCH_LIMIT - 1, review="REVIEW_REQUIRED").action == "wait"


def test_a_merge_that_was_asked_for_is_waited_for_and_never_asked_again_but_what_is_wrong_still_stops():
    ready = parsed()
    assert merge.judge(ready, HEAD, 600, requested=True) == merge.Verdict("wait", "watching", waiting="merging")
    assert merge.judge(ready, HEAD, merge.WATCH_LIMIT + 1, requested=True).state == "gave_up"
    assert merge.judge(parsed(state="MERGED"), HEAD, 600, requested=True).state == "merged"
    assert merge.judge(parsed(state="CLOSED"), HEAD, 600, requested=True).state == "closed"
    assert merge.judge(parsed(head=OTHER), HEAD, 600, requested=True).state == "head_changed"
    assert merge.judge(parsed(checks=[run("a", conclusion="FAILURE")]), HEAD, 600, requested=True).state == "checks_failed"


def test_with_no_approved_commit_known_the_commit_is_not_compared():
    assert verdict(approved="", head=OTHER).action == "merge"


# -- asking gh -----------------------------------------------------------------------------------


class GitHub:
    """gh as the watcher sees it: a pull request whose state the test sets, and every call recorded."""

    def __init__(self, **kwargs: Any) -> None:
        self.view = view_json(**kwargs)
        self.calls: list[list[str]] = []
        self.view_error = ""  # gh's stderr for a view that fails
        self.merge_error = ""  # gh's stderr for a merge that fails
        self.merges = True  # a merge makes the pull request MERGED (False: a merge queue only takes it in)
        self.during_view: Callable[[], None] | None = None

    def merged(self) -> list[list[str]]:
        return [argv for argv in self.calls if argv[1:3] == ["pr", "merge"]]

    def viewed(self) -> list[list[str]]:
        return [argv for argv in self.calls if argv[1:3] == ["pr", "view"]]

    def __call__(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[1:3] == ["pr", "view"]:
            if self.during_view:
                self.during_view()
            if self.view_error:
                return subprocess.CompletedProcess(argv, 1, "", self.view_error)
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.view), "")
        if argv[1:3] == ["pr", "merge"]:
            if self.merge_error:
                return subprocess.CompletedProcess(argv, 1, "", self.merge_error)
            if self.merges:
                self.view = self.view | {"state": "MERGED"}
            return subprocess.CompletedProcess(argv, 0, "", "")
        raise AssertionError(f"unexpected call {argv}")


def test_a_pull_request_is_asked_for_by_number_and_repository_with_the_fields_judged():
    gh = GitHub()
    view = merge.view_pull("gh", "owner/repo", 7, gh)
    assert view.head == HEAD
    argv = gh.calls[0]
    assert argv[:5] == ["gh", "pr", "view", "7", "--repo=owner/repo"] and argv[5] == "--json"
    assert set(argv[6].split(",")) == {
        "state", "isDraft", "mergeable", "mergeStateStatus", "reviewDecision", "headRefOid", "statusCheckRollup",
    }


def test_the_merge_names_the_commit_and_the_method_and_leaves_the_branch_alone():
    gh = GitHub()
    merge.merge_pull("gh", "owner/repo", 7, "squash", HEAD, gh)
    assert gh.calls == [["gh", "pr", "merge", "7", "--repo=owner/repo", "--squash", f"--match-head-commit={HEAD}"]]
    assert not any(arg in ("--auto", "--admin", "--delete-branch", "-d") for arg in gh.calls[0])


@pytest.mark.parametrize("method", ["squash", "merge", "rebase"])
def test_each_method_is_its_own_flag(method: str):
    gh = GitHub()
    merge.merge_pull("gh", "o/r", 1, method, HEAD, gh)  # type: ignore[arg-type]
    assert f"--{method}" in gh.calls[0]


@pytest.mark.parametrize(("method", "head"), [("fast-forward", HEAD), ("squash", ""), ("--admin", HEAD)])
def test_a_merge_without_a_known_method_or_the_approved_commit_is_not_made(method: str, head: str):
    gh = GitHub()
    with pytest.raises(Refusal) as refused:
        merge.merge_pull("gh", "o/r", 1, method, head, gh)  # type: ignore[arg-type]
    assert refused.value.code == "github.failed" and gh.calls == []


@pytest.mark.parametrize(
    ("said", "code"),
    [
        ("To get started with GitHub CLI, please run:  gh auth login", "github.not_logged_in"),
        ("HTTP 401: Bad credentials (https://api.github.com/graphql)", "github.not_logged_in"),
        ("GraphQL: Could not resolve to a PullRequest with the number of 7.", "github.failed"),
        ("dial tcp: lookup api.github.com: no such host", "github.failed"),
    ],
)
def test_what_gh_says_when_it_cannot_is_a_login_problem_or_a_failure_with_its_words(said: str, code: str):
    gh = GitHub()
    gh.view_error = said
    with pytest.raises(Refusal) as refused:
        merge.view_pull("gh", "o/r", 7, gh)
    assert refused.value.code == code
    if code == "github.failed":
        assert refused.value.params["detail"] == said


def test_an_answer_that_is_not_a_pull_request_is_a_failure_not_a_guess():
    with pytest.raises(Refusal) as refused:
        merge.view_pull("gh", "o/r", 7, lambda argv, stdin, timeout: subprocess.CompletedProcess(argv, 0, "<html>", ""))
    assert refused.value.code == "github.failed"


@pytest.mark.parametrize("error", [OSError("no gh"), subprocess.TimeoutExpired("gh", 1)])
def test_gh_that_cannot_run_or_does_not_answer_is_a_failure(error: Exception):
    def broken(argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        raise error

    with pytest.raises(Refusal) as refused:
        merge.view_pull("gh", "o/r", 7, broken)
    assert refused.value.code == "github.failed"


# -- the watcher -----------------------------------------------------------------------------


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class Bus(EventBus):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[list[dict[str, Any]]] = []

    def publish(self, kind: str, **data: Any) -> None:
        if kind == "pulls":
            self.seen.append(data["pulls"])


class Rig:
    def __init__(self, tmp_path: Path, gh: GitHub, *, program: str | None = "/usr/bin/gh") -> None:
        self.path = tmp_path / "pulls.json"
        self.gh, self.clock, self.bus = gh, Clock(), Bus()
        self.program = program
        self.watcher = self.new()

    def new(self) -> PullWatcher:
        return PullWatcher(self.path, program=lambda: self.program, bus=self.bus, runner=self.gh, clock=self.clock, interval=60.0)

    def watch(self, method: merge.Method = "squash", head: str = HEAD) -> str:
        return self.watcher.watch(
            repo="owner/repo", number=7, url=URL, title="Print two", branch="meitapo/print-two", base="main", head=head,
            method=method,
        ).id  # fmt: skip

    def tick(self, seconds: float = 61.0) -> None:
        self.clock.now += seconds
        self.watcher.tick()

    def state(self, watch_id: str) -> dict[str, Any]:
        return next(v for v in self.watcher.views() if v["id"] == watch_id)


@pytest.fixture
def rig(tmp_path: Path) -> Callable[..., Rig]:
    return lambda gh=None, **kw: Rig(tmp_path, gh or GitHub(), **kw)


def test_a_pull_request_that_becomes_green_is_merged_once_with_the_approved_commit(rig):
    r = rig(GitHub(checks=[run("build", "IN_PROGRESS", "")]))
    watch_id = r.watch("rebase")
    r.tick()
    assert r.state(watch_id)["state"] == "watching" and r.state(watch_id)["waiting"] == "checks"
    assert r.state(watch_id)["pending"] == 1 and r.gh.merged() == []
    r.gh.view = view_json(checks=[run("build")])
    r.tick()
    assert r.gh.merged() == [["/usr/bin/gh", "pr", "merge", "7", "--repo=owner/repo", "--rebase", f"--match-head-commit={HEAD}"]]
    assert r.state(watch_id)["state"] == "merged" and r.state(watch_id)["ok"] == 1
    r.tick()
    assert len(r.gh.merged()) == 1  # one that is over is not asked about again


def test_a_pull_request_is_looked_at_once_a_minute_not_on_every_pass(rig):
    r = rig(GitHub(checks=[run("build", "IN_PROGRESS", "")]))
    r.watch()
    r.tick(1)
    r.tick(30)
    assert len(r.gh.viewed()) == 1
    r.tick(31)
    assert len(r.gh.viewed()) == 2


def test_a_failed_check_stops_the_watch_names_it_and_never_merges(rig):
    r = rig(GitHub(checks=[run("build"), run("tests", conclusion="FAILURE")]))
    watch_id = r.watch()
    r.tick()
    got = r.state(watch_id)
    assert (got["state"], got["detail"], got["failed"], got["ok"]) == ("checks_failed", "tests", 1, 1)
    r.gh.view = view_json()  # fixed by a re-run: the watch stays over, the user decides
    r.tick()
    assert r.gh.merged() == []


@pytest.mark.parametrize(
    ("kwargs", "state"),
    [
        ({"review": "CHANGES_REQUESTED"}, "changes_requested"),
        ({"mergeable": "CONFLICTING", "merge_state": "DIRTY"}, "conflict"),
        ({"merge_state": "BEHIND"}, "behind"),
        ({"state": "CLOSED"}, "closed"),
        ({"head": OTHER}, "head_changed"),
    ],
)
def test_what_is_wrong_stops_the_watch_and_nothing_is_merged(rig, kwargs: dict[str, Any], state: str):
    r = rig(GitHub(**kwargs))
    watch_id = r.watch()
    r.tick()
    assert r.state(watch_id)["state"] == state and r.gh.merged() == []


def test_a_pull_request_merged_by_someone_else_is_merged_and_not_merged_again(rig):
    r = rig(GitHub(state="MERGED"))
    watch_id = r.watch()
    r.tick()
    assert r.state(watch_id)["state"] == "merged" and r.gh.merged() == []


def test_a_review_that_is_required_is_waited_for_not_skipped(rig):
    r = rig(GitHub(review="REVIEW_REQUIRED"))
    watch_id = r.watch()
    r.tick()
    assert (r.state(watch_id)["state"], r.state(watch_id)["waiting"]) == ("watching", "review") and r.gh.merged() == []
    r.gh.view = view_json(review="APPROVED")
    r.tick()
    assert r.state(watch_id)["state"] == "merged"


def test_no_checks_are_waited_for_a_little_and_then_stop_the_watch(rig):
    r = rig(GitHub(checks=[]))
    watch_id = r.watch()
    r.tick(61)
    assert (r.state(watch_id)["state"], r.state(watch_id)["waiting"]) == ("watching", "checks")
    r.tick(merge.CHECKS_GRACE)
    assert r.state(watch_id)["state"] == "no_checks" and r.gh.merged() == []


def test_a_wait_of_a_day_is_given_up(rig):
    r = rig(GitHub(review="REVIEW_REQUIRED"))
    watch_id = r.watch()
    r.tick(merge.WATCH_LIMIT + 1)
    assert r.state(watch_id)["state"] == "gave_up" and r.gh.merged() == []


def test_what_gh_cannot_answer_is_tried_again_and_only_many_failures_in_a_row_end_the_watch(rig):
    r = rig(GitHub())
    r.gh.view_error = "dial tcp: i/o timeout"
    watch_id = r.watch()
    for _ in range(FAIL_LIMIT - 1):
        r.tick()
    assert r.state(watch_id)["state"] == "watching" and r.state(watch_id)["detail"] == "dial tcp: i/o timeout"
    r.gh.view_error = ""
    r.tick()  # the network is back: the count starts again, and it is merged
    assert r.state(watch_id)["state"] == "merged"
    r2 = rig(GitHub(), program=None)
    second = r2.watch()
    for _ in range(FAIL_LIMIT):
        r2.tick()
    assert r2.state(second)["state"] == "error" and r2.gh.calls == []  # no gh program here: nothing could be asked


def test_the_count_of_failed_looks_starts_again_after_one_that_worked(rig):
    r = rig(GitHub(checks=[run("build", "IN_PROGRESS", "")]))
    watch_id = r.watch()
    r.gh.view_error = "i/o timeout"
    for _ in range(FAIL_LIMIT - 1):
        r.tick()
    r.gh.view_error = ""
    r.tick()  # one look that worked
    r.gh.view_error = "i/o timeout"
    for _ in range(FAIL_LIMIT - 1):
        r.tick()
    assert r.state(watch_id)["state"] == "watching"
    r.tick()
    assert r.state(watch_id)["state"] == "error"


def test_a_gh_that_is_logged_out_ends_the_watch_at_once(rig):
    r = rig(GitHub())
    r.gh.view_error = "HTTP 401: Bad credentials"
    watch_id = r.watch()
    r.tick()
    assert r.state(watch_id)["state"] == "not_logged_in"


def test_a_merge_gh_refuses_is_a_stop_with_its_words_and_is_not_retried(rig):
    r = rig(GitHub())
    r.gh.merge_error = "GraphQL: Pull request is not mergeable: the base branch policy prohibits the merge."
    watch_id = r.watch()
    r.tick()
    got = r.state(watch_id)
    assert got["state"] == "merge_failed" and "base branch policy" in got["detail"]
    r.tick()
    assert len(r.gh.merged()) == 1


def test_a_merge_that_only_joined_a_queue_is_not_asked_for_again_and_is_merged_when_github_says_so(rig):
    r = rig(GitHub())
    r.gh.merges = False  # gh says yes, GitHub shows the pull request still open: it is in a merge queue
    watch_id = r.watch()
    r.tick()
    assert r.state(watch_id)["state"] == "watching" and r.state(watch_id)["waiting"] == "merging"  # not said merged
    r.tick()
    r.tick()
    assert len(r.gh.merged()) == 1  # a second `gh pr merge` would be refused as "already queued"
    r.gh.view = r.gh.view | {"state": "MERGED"}
    r.tick()
    assert r.state(watch_id)["state"] == "merged" and len(r.gh.merged()) == 1


def test_a_queued_merge_that_is_taken_out_of_the_queue_by_a_closed_pull_request_ends_the_watch(rig):
    r = rig(GitHub())
    r.gh.merges = False
    watch_id = r.watch()
    r.tick()
    r.gh.view = r.gh.view | {"state": "CLOSED"}
    r.tick()
    assert r.state(watch_id)["state"] == "closed"


def test_a_queued_merge_that_never_lands_is_given_up_after_the_day(rig):
    r = rig(GitHub())
    r.gh.merges = False
    watch_id = r.watch()
    r.tick()
    r.tick(merge.WATCH_LIMIT + 1)
    assert r.state(watch_id)["state"] == "gave_up" and len(r.gh.merged()) == 1


def test_merge_now_on_a_queued_pull_request_does_not_ask_again(rig):
    r = rig(GitHub())
    r.gh.merges = False
    watch_id = r.watch()
    r.tick()
    assert r.watcher.merge_now(watch_id).waiting == "merging" and len(r.gh.merged()) == 1


def test_a_watch_the_user_stopped_is_never_merged_even_when_it_is_stopped_while_gh_is_asked(rig):
    r = rig(GitHub())
    watch_id = r.watch()
    r.gh.during_view = lambda: r.watcher.stop(watch_id)
    r.tick()
    assert r.state(watch_id)["state"] == "stopped" and r.gh.merged() == []
    r.gh.during_view = None
    r.tick()
    assert r.gh.viewed()[1:] == [] and r.gh.merged() == []  # and it is not looked at again


def test_a_stop_by_the_user_is_not_turned_into_what_gh_said_meanwhile_except_a_merge(rig):
    r = rig(GitHub(checks=[run("build", conclusion="FAILURE")]))
    watch_id = r.watch()
    r.gh.during_view = lambda: r.watcher.stop(watch_id)
    r.tick()
    assert r.state(watch_id)["state"] == "stopped"  # not "checks_failed": the user's word stays
    r.gh.during_view = None
    other = rig(GitHub(state="MERGED"))
    merged = other.watch()
    other.gh.during_view = lambda: other.watcher.stop(merged)
    other.tick()
    assert other.state(merged)["state"] == "merged"  # what happened on GitHub is a fact


def test_stopping_twice_changes_nothing(rig):
    r = rig(GitHub())
    watch_id = r.watch()
    r.watcher.stop(watch_id)
    r.watcher.stop(watch_id)
    assert r.state(watch_id)["state"] == "stopped"


def test_the_list_survives_a_restart_and_goes_on(rig):
    r = rig(GitHub(checks=[run("build", "IN_PROGRESS", "")]))
    watch_id = r.watch()
    r.tick()
    again = r.new()
    assert [v["id"] for v in again.views()] == [watch_id]
    r.gh.view = view_json()
    r.watcher = again
    r.tick()
    assert r.state(watch_id)["state"] == "merged"
    assert r.new().views()[0]["state"] == "merged"  # and what became of it is kept


def test_what_the_user_sees_is_published_with_each_look_and_not_between_them(rig):
    r = rig(GitHub(checks=[run("build", "IN_PROGRESS", "")]))
    r.watch()
    after_watch = len(r.bus.seen)
    r.tick(1)  # the first look
    assert len(r.bus.seen) == after_watch + 1
    r.tick(5)  # not due yet: nothing is asked and nothing is said
    assert len(r.bus.seen) == after_watch + 1 and len(r.gh.viewed()) == 1
    assert r.bus.seen[-1][0]["pending"] == 1 and "failures" not in r.bus.seen[-1][0]


def test_the_list_file_holds_no_secret_and_is_written_whole(rig, tmp_path: Path):
    r = rig(GitHub())
    r.watch()
    data = json.loads(r.path.read_text())
    assert data["version"] == 1 and data["pulls"][0]["head"] == HEAD
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".pulls-")] == []  # no temporary file left


@pytest.mark.parametrize("text", ["", "{", "[]", '{"pulls": 3}', '{"pulls": [{"id": "x"}]}', '{"pulls": [null]}'])
def test_a_list_that_cannot_be_read_starts_empty_and_is_replaced_by_the_next_one(rig, tmp_path: Path, text: str):
    (tmp_path / "pulls.json").write_text(text)
    r = rig(GitHub())
    assert r.watcher.views() == []
    r.watch()
    assert len(r.new().views()) == 1


def test_the_same_pull_request_watched_again_replaces_the_old_watch(rig):
    r = rig(GitHub())
    first = r.watch()
    second = r.watch("merge")
    assert [v["id"] for v in r.watcher.views()] == [second] and first != second


def test_a_watch_needs_a_known_method_and_the_commit(rig):
    r = rig(GitHub())
    with pytest.raises(Refusal):
        r.watch(head="")
    with pytest.raises(Refusal):
        r.watch(method="fast-forward")  # type: ignore[arg-type]
    assert r.watcher.views() == []


def test_a_list_that_is_long_drops_the_oldest_that_are_over_and_never_one_that_is_watched(rig):
    r = rig(GitHub(state="MERGED"))
    ids = []
    for number in range(MAX_LISTED + 5):
        ids.append(
            r.watcher.watch(
                repo="o/r", number=number + 1, url=URL, title="t", branch="b", base="main", head=HEAD, method="squash"
            ).id  # fmt: skip
        )
    r.watcher.tick()  # every one is looked at, found merged: over
    r.watcher.watch(repo="o/r", number=999, url=URL, title="t", branch="b", base="main", head=HEAD, method="squash")
    assert len(r.watcher.views()) <= MAX_LISTED
    assert r.watcher.views()[0]["number"] == 999


def test_one_that_is_over_and_a_week_old_is_forgotten_when_the_list_is_next_changed(rig):
    r = rig(GitHub(state="MERGED"))
    old = r.watch()
    r.tick()
    r.clock.now += 8 * 24 * 3600
    r.watcher.watch(repo="o/r", number=8, url=URL, title="t", branch="b", base="main", head=HEAD, method="squash")
    assert old not in [v["id"] for v in r.watcher.views()]


def test_one_that_was_stopped_before_its_first_look_is_forgotten_after_a_week_too(rig):
    r = rig(GitHub())
    stopped = r.watch()
    r.watcher.stop(stopped)  # never looked at: `checked` is still 0
    r.clock.now += 8 * 24 * 3600
    r.watcher.watch(repo="o/r", number=8, url=URL, title="t", branch="b", base="main", head=HEAD, method="squash")
    assert stopped not in [v["id"] for v in r.watcher.views()]


def test_one_that_is_watched_is_never_forgotten_however_old(rig):
    r = rig(GitHub(review="REVIEW_REQUIRED"))
    waiting = r.watch()
    r.clock.now += 30 * 24 * 3600
    r.watcher.watch(repo="o/r", number=8, url=URL, title="t", branch="b", base="main", head=HEAD, method="squash")
    assert waiting in [v["id"] for v in r.watcher.views()]


# -- the user's own actions ------------------------------------------------------------------


def test_merge_now_merges_a_watch_that_found_no_checks(rig):
    r = rig(GitHub(checks=[]))
    watch_id = r.watch()
    r.tick(merge.CHECKS_GRACE + 100)
    assert r.state(watch_id)["state"] == "no_checks"
    got = r.watcher.merge_now(watch_id)
    assert got.state == "merged" and len(r.gh.merged()) == 1 and f"--match-head-commit={HEAD}" in r.gh.merged()[0]


def test_merge_now_does_not_wait_for_a_review_or_running_checks(rig):
    r = rig(GitHub(checks=[run("build", "IN_PROGRESS", "")]))
    watch_id = r.watch()
    assert r.watcher.merge_now(watch_id).state == "merged"


@pytest.mark.parametrize(
    ("kwargs", "state"),
    [
        ({"checks": [run("build", conclusion="FAILURE")]}, "checks_failed"),
        ({"review": "CHANGES_REQUESTED"}, "changes_requested"),
        ({"mergeable": "CONFLICTING"}, "conflict"),
        ({"head": OTHER}, "head_changed"),
        ({"state": "CLOSED"}, "closed"),
    ],
)
def test_merge_now_still_stops_at_what_is_wrong_and_says_so(rig, kwargs: dict[str, Any], state: str):
    r = rig(GitHub(**kwargs))
    watch_id = r.watch()
    with pytest.raises(Refusal) as refused:
        r.watcher.merge_now(watch_id)
    assert refused.value.code == "github.pull_not_ready" and refused.value.params["state"] == state
    assert r.gh.merged() == [] and r.state(watch_id)["state"] == state


def test_merge_now_on_a_pull_request_already_merged_on_github_says_merged_and_merges_nothing(rig):
    r = rig(GitHub(state="MERGED"))
    watch_id = r.watch()
    assert r.watcher.merge_now(watch_id).state == "merged" and r.gh.merged() == []


@pytest.mark.parametrize("state", ["merged", "closed", "checks_failed", "conflict", "stopped", "head_changed", "changes_requested"])
def test_merge_now_is_only_for_a_watch_that_waits_or_stopped_for_want_of_facts(rig, state: str):
    r = rig(GitHub())
    watch_id = r.watch()
    next(w for w in r.watcher._watches if w.id == watch_id).state = state  # type: ignore[assignment]
    with pytest.raises(Refusal) as refused:
        r.watcher.merge_now(watch_id)
    assert refused.value.code == "github.pull_not_ready" and r.gh.calls == []


def test_merge_now_that_gh_refuses_says_so_on_the_watch(rig):
    r = rig(GitHub())
    r.gh.merge_error = "Pull request is not mergeable"
    watch_id = r.watch()
    assert r.watcher.merge_now(watch_id).state == "merge_failed"


def test_merge_now_without_gh_is_refused(rig):
    r = rig(GitHub(), program=None)
    watch_id = r.watch()
    with pytest.raises(Refusal) as refused:
        r.watcher.merge_now(watch_id)
    assert refused.value.code == "github.failed"


def test_a_watch_that_is_not_in_the_list_is_unknown(rig):
    r = rig(GitHub())
    for action in (r.watcher.merge_now, r.watcher.stop, r.watcher.forget):
        with pytest.raises(Refusal) as refused:
            action("nope")
        assert refused.value.code == "github.pull_unknown"


def test_forget_takes_out_one_that_is_over_and_refuses_one_that_is_watched(rig):
    r = rig(GitHub())
    watch_id = r.watch()
    with pytest.raises(Refusal) as refused:
        r.watcher.forget(watch_id)
    assert refused.value.code == "github.pull_watching"
    r.watcher.stop(watch_id)
    r.watcher.forget(watch_id)
    assert r.watcher.views() == [] and r.new().views() == []


def test_the_thread_starts_looks_and_closes(rig):
    r = rig(GitHub())
    r.watch()
    r.watcher.start()
    r.watcher.start()  # twice: still one thread
    r.watcher.close()
    assert r.watcher._thread is not None and not r.watcher._thread.is_alive()
