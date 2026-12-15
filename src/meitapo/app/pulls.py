"""Pull requests Meitapo merges when they are ready (decision 99): the ones the user asked for in the
pull request sheet, kept on disk so a restart carries on, and looked at about once a minute while the
app is open (nothing runs while it is closed; the list is checked again when it starts).

The user's tick in the sheet is the approval, and it is for that one pull request, the commit that was
pushed, and the method chosen there. What is decided from GitHub's facts is in `github/merge.py`; this
keeps the list, asks gh, merges, and says what became of each one (`pulls` event). Meitapo's own folder
is never reachable by the model, so a watch can only come from the sheet.

Errors the user sees are Refusals with codes the interface translates.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict

from meitapo.app.events import EventBus
from meitapo.errors import Refusal
from meitapo.github import cli, merge
from meitapo.github.merge import Method, State, Waiting

log = logging.getLogger(__name__)

POLL_INTERVAL = 60.0  # seconds between two looks at one pull request
LOOP = 5.0  # seconds between two looks at which are due
FAIL_LIMIT = 10  # looks in a row that gh could not make before the wait is given up
KEEP_FINISHED = 7 * 24 * 3600.0  # seconds a pull request that is over stays in the list
MAX_LISTED = 50
# Where the user may merge by hand: it waits (or stopped for want of facts), and nothing says it must not.
MERGEABLE_BY_HAND: tuple[State, ...] = ("watching", "no_checks", "gave_up", "merge_failed", "error", "not_logged_in")


class Watch(BaseModel):
    """One pull request being watched, or one that was (the user's list). The state the app works on, so mutable."""

    model_config = ConfigDict(extra="forbid")

    id: str
    repo: str  # owner/name
    number: int
    url: str
    title: str
    branch: str
    base: str
    head: str  # the commit the user approved: nothing else is merged
    method: Method
    created: float
    state: State = "watching"
    waiting: Waiting = ""
    detail: str = ""  # what GitHub or gh said that the user needs (the checks that failed, gh's own words)
    ok: int = 0  # checks that passed, are running, failed
    pending: int = 0
    failed: int = 0
    checked: float = 0.0
    failures: int = 0  # looks in a row that gh could not make
    requested: bool = False  # gh accepted the merge: a pull request still open is being merged (a queue), not merged again


class PullWatcher:
    def __init__(
        self,
        path: Path,
        *,
        program: Callable[[], str | None],
        bus: EventBus | None = None,
        runner: cli.Runner = cli.run,
        clock: Callable[[], float] = time.time,
        interval: float = POLL_INTERVAL,
    ) -> None:
        self._path = path
        self._program = program
        self._bus = bus
        self._runner = runner
        self._clock = clock
        self._interval = interval
        self._lock = threading.RLock()  # the list
        self._busy = threading.Lock()  # one conversation with GitHub at a time
        self._quit = threading.Event()
        self._thread: threading.Thread | None = None
        self._watches: list[Watch] = self._load()
        self._tidy()

    # -- the list ----------------------------------------------------------------------------

    def views(self) -> list[dict[str, Any]]:
        """The list as the interface shows it: the newest first."""
        with self._lock:
            return [w.model_dump(mode="json", exclude={"failures"}) for w in reversed(self._watches)]

    def watch(self, *, repo: str, number: int, url: str, title: str, branch: str, base: str, head: str, method: Method) -> Watch:
        """Starts watching a pull request just made. One for the same pull request is replaced (the sheet
        pressed again after a failure)."""
        if method not in merge.METHODS or not head:
            raise Refusal("a pull request is watched with a known method and its commit", "github.failed", detail="bad watch")
        watch = Watch(
            id=uuid.uuid4().hex[:12], repo=repo, number=number, url=url, title=title[:200], branch=branch,
            base=base, head=head, method=method, created=self._clock(),
        )  # fmt: skip
        with self._lock:
            self._watches = [w for w in self._watches if (w.repo, w.number) != (repo, number)] + [watch]
            self._tidy()
            self._changed()
        return watch.model_copy()

    def stop(self, watch_id: str) -> Watch:
        """The user stops waiting: Meitapo will not merge it. One that is over stays as it ended."""
        with self._lock:
            watch = self._find(watch_id)
            if watch.state == "watching":
                self._set(watch, state="stopped", waiting="", detail="")
            return watch.model_copy()

    def forget(self, watch_id: str) -> None:
        """Takes one that is over out of the list."""
        with self._lock:
            watch = self._find(watch_id)
            if watch.state == "watching":
                raise Refusal("the pull request is still watched", "github.pull_watching")
            self._watches = [w for w in self._watches if w.id != watch_id]
            self._changed()

    def merge_now(self, watch_id: str) -> Watch:
        """The user merges it now (without waiting for the checks, for a review, or for the first check to
        appear). What is wrong is still a stop: a failed check, a change asked for, a conflict, and a branch
        that holds another commit than the one the user approved."""
        with self._busy:
            with self._lock:
                watch = self._find(watch_id).model_copy()
            if watch.state not in MERGEABLE_BY_HAND:
                raise Refusal("this pull request cannot be merged from here", "github.pull_not_ready", state=watch.state)
            binary = self._program()
            if binary is None:
                raise Refusal("gh is not installed", "github.failed", detail="gh is not installed")
            view = merge.view_pull(binary, watch.repo, watch.number, self._runner)
            verdict = merge.judge(view, watch.head, 0.0, requested=watch.requested)
            if verdict.action == "stop":
                self._apply(watch_id, view, verdict)
                if verdict.state == "merged":
                    return self._get(watch_id)
                raise Refusal("the pull request is not ready to merge", "github.pull_not_ready", state=verdict.state)
            if verdict.waiting == "merging":  # already asked for: asking again would be refused
                self._apply(watch_id, view, verdict)
                return self._get(watch_id)
            self._merge(watch_id, binary)
            return self._get(watch_id)

    # -- the looking ---------------------------------------------------------------------------

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="meitapo-pulls", daemon=True)
            self._thread.start()

    def close(self) -> None:
        self._quit.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._quit.wait(LOOP):
            try:
                self.tick()
            except Exception:
                log.exception("watching pull requests failed")  # one bad look must not end the watching

    def tick(self) -> None:
        """Looks at every pull request that is due, and merges the ones that are ready."""
        with self._busy:
            now = self._clock()
            with self._lock:
                due = [w.id for w in self._watches if w.state == "watching" and now - w.checked >= self._interval]
            for watch_id in due:
                self._look(watch_id)

    def _look(self, watch_id: str) -> None:
        watch = self._get(watch_id)
        if watch.state != "watching":
            return  # the user stopped it meanwhile
        binary = self._program()
        try:
            if binary is None:
                raise Refusal("gh is not installed", "github.failed", detail="gh is not installed")
            view = merge.view_pull(binary, watch.repo, watch.number, self._runner)
        except Refusal as exc:
            self._unreachable(watch_id, exc)
            return
        verdict = merge.judge(view, watch.head, self._clock() - watch.created, requested=watch.requested)
        self._apply(watch_id, view, verdict)
        if verdict.action == "merge" and binary is not None:
            self._merge(watch_id, binary)

    def _merge(self, watch_id: str, binary: str) -> None:
        watch = self._get(watch_id)
        if watch.state not in MERGEABLE_BY_HAND:
            return  # the user stopped it while GitHub was asked
        try:
            merge.merge_pull(binary, watch.repo, watch.number, watch.method, watch.head, self._runner)
        except Refusal as exc:
            if exc.code == "github.not_logged_in":
                self._finish(watch_id, "not_logged_in")
            else:
                self._finish(watch_id, "merge_failed", detail=exc.params.get("detail", ""))
            return
        with self._lock:
            self._set(self._find(watch_id), requested=True)  # from now on a pull request that is open is being merged
        try:  # merged: said only when GitHub says so (a merge queue only takes it in)
            view = merge.view_pull(binary, watch.repo, watch.number, self._runner)
        except Refusal:
            return  # the next look finds out
        self._apply(watch_id, view, merge.judge(view, watch.head, 0.0, requested=True))

    def _apply(self, watch_id: str, view: merge.PullView, verdict: merge.Verdict) -> None:
        """Takes in what GitHub says. A pull request the user stopped stays stopped, unless it was merged."""
        checks = view.checks
        with self._lock:
            watch = self._find(watch_id)
            fields: dict[str, Any] = {
                "ok": checks.ok, "pending": checks.pending, "failed": len(checks.failed),
                "checked": self._clock(), "failures": 0,
            }  # fmt: skip
            if watch.state in MERGEABLE_BY_HAND:
                if verdict.action == "stop":
                    fields |= {"state": verdict.state, "waiting": verdict.waiting, "detail": verdict.detail}
                elif watch.state == "watching":
                    fields |= {"waiting": verdict.waiting, "detail": ""}
            elif watch.state == "stopped" and verdict.state == "merged":
                fields |= {"state": "merged", "waiting": "", "detail": ""}
            self._set(watch, **fields)

    def _unreachable(self, watch_id: str, exc: Refusal) -> None:
        if exc.code == "github.not_logged_in":
            self._finish(watch_id, "not_logged_in")
            return
        with self._lock:
            watch = self._find(watch_id)
            failures = watch.failures + 1
            said = exc.params.get("detail", "")
            if failures >= FAIL_LIMIT:
                self._set(watch, state="error", waiting="", detail=said, failures=failures, checked=self._clock())
            else:
                self._set(watch, failures=failures, detail=said, checked=self._clock())

    def _finish(self, watch_id: str, state: State, detail: str = "") -> None:
        with self._lock:
            self._set(self._find(watch_id), state=state, waiting="", detail=detail, checked=self._clock())

    # -- keeping it ----------------------------------------------------------------------------

    def _find(self, watch_id: str) -> Watch:
        for watch in self._watches:
            if watch.id == watch_id:
                return watch
        raise Refusal("there is no such pull request in the list", "github.pull_unknown")

    def _get(self, watch_id: str) -> Watch:
        with self._lock:
            return self._find(watch_id).model_copy()

    def _set(self, watch: Watch, **fields: Any) -> None:
        """Changes the watch; saved and published when something the user sees changed."""
        before = watch.model_dump()
        for name, value in fields.items():
            setattr(watch, name, value)
        if watch.model_dump() != before:
            self._changed()

    def _changed(self) -> None:
        self._save()
        if self._bus is not None:
            self._bus.publish("pulls", pulls=self.views())

    def _tidy(self) -> None:
        """Forgets what is over and old, and the oldest of what is over when the list is long."""
        now = self._clock()
        # A pull request that is over is kept a week from its last look, or from when it was made when it was
        # never looked at (one stopped at once).
        kept = [w for w in self._watches if w.state == "watching" or now - max(w.checked, w.created) < KEEP_FINISHED]
        while len(kept) > MAX_LISTED:
            over = next((w for w in kept if w.state != "watching"), None)
            if over is None:
                break
            kept.remove(over)
        self._watches = kept

    def _load(self) -> list[Watch]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return [Watch.model_validate(item) for item in data["pulls"]]
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError):
            log.warning("the list of watched pull requests could not be read; it starts empty")
            return []

    def _save(self) -> None:
        """Written whole through a temporary file, so a crash cannot leave half of it."""
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".pulls-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump({"version": 1, "pulls": [w.model_dump(mode="json") for w in self._watches]}, handle, indent=2)
                os.replace(tmp, self._path)
            except OSError:
                Path(tmp).unlink(missing_ok=True)
                raise
        except OSError:
            log.exception("the list of watched pull requests could not be saved")
