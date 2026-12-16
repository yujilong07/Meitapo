"""Merging a pull request once it is ready (decision 99): what gh says about it, whether it is
ready, and the merge.

Ready is a decision made on facts GitHub reports, never on a guess: the checks on the commit
that was pushed are all green (none failed, none still running, and at least one reported),
nobody asked for changes, the review the repository requires (if any) is given, the branch has
no conflict, and the branch still holds the commit the user approved. Anything that cannot be told
is a wait, and a wait that does not end is a stop that says so. The merge names that commit
(`--match-head-commit`), so a push made between the check and the merge is refused by GitHub.

The judgement (`judge`) is pure: a parsed view in, a verdict out. The gh calls go through a runner
as in `cli.py`; the tests never reach the network.

Errors the user sees are Refusals with codes the interface translates.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from typing import Literal

from meitapo.errors import Refusal
from meitapo.github.cli import ISSUE_TIMEOUT, PROBE_TIMEOUT, Runner, last_line, run

Method = Literal["squash", "merge", "rebase"]
METHODS: tuple[Method, ...] = ("squash", "merge", "rebase")
# Where a watched pull request is. `watching` is the only one that moves by itself.
State = Literal[
    "watching", "merged", "closed", "checks_failed", "changes_requested", "conflict", "behind",
    "head_changed", "no_checks", "gave_up", "merge_failed", "not_logged_in", "error", "stopped",
]  # fmt: skip
# Why a `watching` one has not merged yet (`merging`: GitHub accepted the merge and has not finished it, as a merge queue does).
Waiting = Literal["", "checks", "review", "draft", "blocked", "unknown", "merging"]

CHECKS_GRACE = 180.0  # seconds after the pull request was made that GitHub has to report its first check
WATCH_LIMIT = 24 * 3600.0  # seconds a pull request is waited for: after that the wait is given up, said so

# What a check reports. A conclusion this does not know is not green.
_GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
_PENDING_STATUS = {"QUEUED", "IN_PROGRESS", "WAITING", "PENDING", "REQUESTED"}
_PENDING_CONTEXT = {"PENDING", "EXPECTED"}
NOT_LOGGED_IN = re.compile(r"gh auth login|not logged in|authentication|HTTP 401|bad credentials", re.IGNORECASE)
_FIELDS = "state,isDraft,mergeable,mergeStateStatus,reviewDecision,headRefOid,statusCheckRollup"


@dataclass(frozen=True)
class Checks:
    ok: int = 0
    pending: int = 0
    failed: tuple[str, ...] = field(default=())  # names of the checks that did not pass

    @property
    def total(self) -> int:
        return self.ok + self.pending + len(self.failed)


@dataclass(frozen=True)
class PullView:
    """What GitHub says about a pull request now."""

    state: str  # OPEN, CLOSED, MERGED
    draft: bool
    mergeable: str  # MERGEABLE, CONFLICTING, UNKNOWN
    merge_state: str  # CLEAN, DIRTY, BEHIND, BLOCKED, UNSTABLE, DRAFT, HAS_HOOKS, UNKNOWN
    review: str  # APPROVED, CHANGES_REQUESTED, REVIEW_REQUIRED, or "" when the repository asks for none
    head: str  # the commit the branch holds
    checks: Checks


@dataclass(frozen=True)
class Verdict:
    action: Literal["wait", "merge", "stop"]
    state: State = "watching"  # where the pull request is after this
    waiting: Waiting = ""  # why it is not merged yet (a wait)
    detail: str = ""  # names the user needs: the checks that failed


def parse_view(text: str) -> PullView | None:
    """gh's `pr view --json` answer as a view; None when it is not one (nothing is guessed)."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("state"), str):
        return None
    rollup = data.get("statusCheckRollup")
    return PullView(
        state=data["state"].upper(),
        draft=data.get("isDraft") is True,
        mergeable=str(data.get("mergeable") or "UNKNOWN").upper(),
        merge_state=str(data.get("mergeStateStatus") or "UNKNOWN").upper(),
        review=str(data.get("reviewDecision") or "").upper(),
        head=str(data.get("headRefOid") or ""),
        checks=read_checks(rollup if isinstance(rollup, list) else []),
    )


def read_checks(rollup: list[object]) -> Checks:
    """A pull request's `statusCheckRollup` as gh gives it."""
    ok, pending, failed = 0, 0, []
    for item in rollup:
        if not isinstance(item, dict):
            failed.append("?")
            continue
        if "context" in item:  # a commit status: its state tells
            name, state = str(item.get("context") or "?"), str(item.get("state") or "").upper()
            green, waits = state == "SUCCESS", state in _PENDING_CONTEXT
        else:  # a check run: running, or finished with a conclusion
            name = str(item.get("name") or "?")
            status = str(item.get("status") or "").upper()
            waits = status != "COMPLETED" and (status in _PENDING_STATUS or status == "")
            green = status == "COMPLETED" and str(item.get("conclusion") or "").upper() in _GREEN
        if green:
            ok += 1
        elif waits:
            pending += 1
        else:
            failed.append(name[:80])
    return Checks(ok=ok, pending=pending, failed=tuple(failed))


def judge(
    view: PullView, approved: str, age: float, *, requested: bool = False, grace: float = CHECKS_GRACE, limit: float = WATCH_LIMIT
) -> Verdict:
    """What to do with a pull request that was made `age` seconds ago and whose approved commit is
    `approved`: merge it, wait, or stop (and why). `requested`: the merge was already asked for and GitHub
    accepted it, so a pull request that is still open is being merged (a queue), not to be merged again."""
    if view.state == "MERGED":
        return Verdict("stop", "merged")
    if view.state == "CLOSED":
        return Verdict("stop", "closed")
    if approved and view.head != approved:
        return Verdict("stop", "head_changed")  # what is there is not what the user approved
    if view.checks.failed:
        return Verdict("stop", "checks_failed", detail=", ".join(view.checks.failed[:3]))
    if view.review == "CHANGES_REQUESTED":
        return Verdict("stop", "changes_requested")
    if view.mergeable == "CONFLICTING" or view.merge_state == "DIRTY":
        return Verdict("stop", "conflict")
    if view.merge_state == "BEHIND":
        return Verdict("stop", "behind")
    waiting = _waiting(view, age, grace)
    if waiting is None:
        if not requested:
            return Verdict("merge", "watching")
        waiting = "merging"
    if isinstance(waiting, Verdict):
        return waiting
    if age > limit:
        return Verdict("stop", "gave_up", waiting=waiting)
    return Verdict("wait", "watching", waiting=waiting)


def _waiting(view: PullView, age: float, grace: float) -> Waiting | Verdict | None:
    """Why a pull request without a reason to stop is not ready; None when it is."""
    if view.draft:
        return "draft"
    if view.checks.pending:
        return "checks"
    if view.checks.total == 0:
        # Nothing was reported: that is not green. GitHub may only be slow to start the checks.
        return "checks" if age < grace else Verdict("stop", "no_checks")
    if view.review == "REVIEW_REQUIRED":
        return "review"
    if view.merge_state in ("BLOCKED", "DRAFT"):
        return "blocked"
    if view.mergeable != "MERGEABLE" or view.merge_state == "UNKNOWN":
        return "unknown"  # GitHub is still working it out
    return None


def view_pull(binary: str, repo: str, number: int, runner: Runner = run) -> PullView:
    """The pull request as GitHub says it is now. Raises Refusal `github.not_logged_in` when gh has no
    login, `github.failed` when gh or its answer is not usable."""
    argv = [binary, "pr", "view", str(number), f"--repo={repo}", "--json", _FIELDS]
    done = _call(argv, PROBE_TIMEOUT * 3, runner)
    if done.returncode != 0:
        raise _failed(done)
    view = parse_view(done.stdout)
    if view is None:
        raise Refusal("gh answered nothing usable about the pull request", "github.failed", detail="unreadable answer")
    return view


def merge_pull(binary: str, repo: str, number: int, method: Method, head: str, runner: Runner = run) -> None:
    """Merges the pull request, and only if its branch still holds `head`. The branch is left as it is
    (the repository may delete it itself). Raises Refusal `github.failed` with what gh said."""
    if method not in METHODS or not head:
        raise Refusal("a merge needs a known method and the approved commit", "github.failed", detail="bad merge request")
    argv = [binary, "pr", "merge", str(number), f"--repo={repo}", f"--{method}", f"--match-head-commit={head}"]
    done = _call(argv, ISSUE_TIMEOUT, runner)
    if done.returncode != 0:
        raise _failed(done)


def _call(argv: list[str], timeout: float, runner: Runner) -> subprocess.CompletedProcess[str]:
    try:
        return runner(argv, "", timeout)
    except subprocess.TimeoutExpired as exc:
        raise Refusal("gh did not answer in time", "github.failed", detail="timed out") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refusal(f"gh could not run: {exc}", "github.failed", detail=exc) from exc


def _failed(done: subprocess.CompletedProcess[str]) -> Refusal:
    said = last_line(done.stderr) or last_line(done.stdout) or f"exit code {done.returncode}"
    if NOT_LOGGED_IN.search(done.stderr):
        return Refusal("gh is not logged in to GitHub", "github.not_logged_in")
    return Refusal(f"gh failed: {said}", "github.failed", detail=said)
