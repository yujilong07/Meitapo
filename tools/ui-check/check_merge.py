"""Clicks through the opt-in merge of a pull request in the built interface (decision 99).

The project is a real git repository (pushes go to a bare repository next to it), a stub model server
writes the draft, and a fake gh answers `pr create`, `pr view` and `pr merge` the way gh does, so nothing
reaches GitHub. The pull request watcher is the real one with its thread not started: the check calls
`tick()` when it wants a look. The checks: the sheet offers the merge and it is off; ticking it offers
the method; the created sheet says the pull request is watched; the settings list it with what it waits
for; a green one is merged with the approved commit and the method chosen, and a popup says so; a failed
check is a popup that says why and nothing is merged; with no checks the user's own "merge now" asks a
second time before it merges; a stop is silent and the watch is not looked at again.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_merge.py [OUT_DIR]

OUT_DIR (a temporary folder when not given) gets the home folder, the screenshots in
OUT_DIR/shots and the core's files. Exit code 0 when every check passes.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from webkit_driver import Report, Window, settle, start_core

from meitapo.agent.changes import view
from meitapo.app.chat import Message, ToolCall
from meitapo.app.events import EventBus
from meitapo.app.github import GithubService
from meitapo.app.pulls import PullWatcher
from meitapo.github import cli, merge

REMOTE = "https://github.com/owner/repo.git"
DRAFT = {"title": "Print two", "body": "Prints two instead of one."}
REQUEST = "Print two instead of one"
HEAD = "c" * 40


class StubModel(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = json.dumps({"choices": [{"message": {"content": json.dumps(DRAFT)}, "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


def check_run(name: str, status: str = "COMPLETED", conclusion: str = "SUCCESS") -> dict:
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion}


def pull_view(head: str, checks: list[dict]) -> dict:
    return {
        "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "",
        "headRefOid": head, "statusCheckRollup": checks,
    }  # fmt: skip


class FakeGh:
    """The real git; gh answers its version, its login, the pull request it was told, and what GitHub says of each one."""

    def __init__(self) -> None:
        self.created: list[list[str]] = []
        self.merges: list[list[str]] = []
        self.views: dict[int, dict] = {}

    def __call__(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return cli.run(argv, stdin, timeout)
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "gh version 2.107.0 (fake)\n", "")
        if argv[1:] == ["auth", "status"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        if argv[1:3] == ["pr", "view"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.views[int(argv[3])]), "")
        if argv[1:3] == ["pr", "merge"]:
            self.merges.append(argv)
            number = int(argv[3])
            self.views[number] = self.views[number] | {"state": "MERGED"}
            return subprocess.CompletedProcess(argv, 0, "", "")
        self.created.append(argv)
        return subprocess.CompletedProcess(argv, 0, "https://github.com/owner/repo/pull/7\n", "")


class Clock:
    def __init__(self) -> None:
        self.now = time.time()

    def __call__(self) -> float:
        return self.now


def git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True).stdout


def rows(window: Window) -> list[dict]:
    return window.ev(
        "[...document.querySelectorAll('.pullrow')].map((r) => ({"
        "num: r.querySelector('.num').textContent.trim(), state: r.dataset.state,"
        "text: r.innerText.replace(/\\s+/g, ' ').trim(),"
        "buttons: [...r.querySelectorAll('button')].map((b) => b.textContent.trim())}))"
    )


def popups(window: Window) -> list[str]:
    return window.ev("[...document.querySelectorAll('.alerts .alert .text')].map((a) => a.innerText.replace(/\\s+/g, ' ').trim())")


def main(out: Path) -> int:
    report = Report()
    os.environ.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    real_which = shutil.which
    shutil.which = lambda name, *a, **k: "/usr/bin/gh" if name == "gh" else real_which(name, *a, **k)
    server = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    gh, clock = FakeGh(), Clock()

    def watcher(bus: EventBus) -> PullWatcher:
        return PullWatcher(out / "pulls.json", program=lambda: "/usr/bin/gh", bus=bus, runner=gh, clock=clock, interval=0.0)

    core = start_core(out, model_url=f"http://127.0.0.1:{server.server_address[1]}", github=GithubService(runner=gh), pulls=watcher)
    assert core.pulls is not None
    remote = out / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
    shop = core.home / "shop"
    shop.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(shop)], check=True)
    git(shop, "config", "user.name", "Test User")
    git(shop, "config", "user.email", "test@example.org")
    (shop / "app.py").write_text("print('one')\n")
    git(shop, "add", ".")
    git(shop, "commit", "-q", "-m", "first")
    git(shop, "remote", "add", "origin", REMOTE)
    git(shop, "config", f"url.{remote}.pushInsteadOf", REMOTE)
    git(shop, "push", "-q", "origin", "main")
    git(shop, "remote", "set-head", "origin", "main")

    project = core.chats.new_project(str(shop), "Shop")
    feature = core.chats.new_feature(project.id, "Two", "Print two instead of one.")
    core.chats.tasks.add(feature.chat_id, REQUEST, False)
    chat = core.chats.get(feature.chat_id)
    made = core.chats.changes.propose(chat.id, shop / "app.py", "~/shop/app.py", "print('two')\n")
    done = core.chats.changes.apply(made.id)
    chat.messages.append(
        Message(role="assistant", content="Done.", tool_calls=[ToolCall(id="c1", name="write_file", status="done", change=view(done))])
    )
    core.chats._save(chat)

    shots = out / "shots"
    window = Window()
    try:
        window.open(core, feature.chat_id)
        window.ev("document.querySelector('section.work header .round').click()")
        window.until("!!document.querySelector('[role=menuitem]')")
        window.click_text("[role=menuitem]", "Open pull request")
        window.until("document.querySelector('#pull-title') && document.querySelector('#pull-title').value === 'Print two'")

        # --- the sheet: the merge is offered, off, and asks for its method only when ticked -----------
        box = "document.querySelector('.sheet .merge input')"
        report.check("the sheet offers the merge", "Merge when the checks pass" in window.ev("document.querySelector('.sheet .merge').innerText"), "")
        report.check("the merge is off at first", window.ev(f"{box}.checked") is False, "")
        report.check("no method is asked while it is off", window.ev("!document.querySelector('.sheet .method')") is True, "")
        note = window.ev("document.querySelector('.sheet .merge small').textContent")
        report.check(
            "the note says what Meitapo will do and when",
            "once a minute" in note and "every check is green" in note and "nobody asked for changes" in note and "this commit" in note, note,
        )
        window.ev(f"{box}.click()")
        window.until("!!document.querySelector('.sheet .method [role=radio]')")
        options = window.ev("[...document.querySelectorAll('.sheet .method [role=radio]')].map((b) => b.textContent.trim())")
        report.check("ticked, the three methods are offered", options == ["One commit (squash)", "Merge commit", "Rebase"], str(options))
        report.check(
            "squash is the one chosen at first",
            window.ev("document.querySelector('.sheet .method [aria-checked=true]').textContent.trim()") == "One commit (squash)", "",
        )
        window.click_text(".sheet .method [role=radio]", "Rebase")
        window.snap(shots / "merge-sheet.png")
        window.click_text(".sheet .footer .btn.primary", "Create pull request")
        window.until("!!document.querySelector('.sheet .made .url')")
        hint = window.ev("[...document.querySelectorAll('.sheet .made .hint')].map((p) => p.textContent.trim()).join(' | ')")
        report.check("the created sheet says Meitapo is watching it", "Meitapo is watching it and will merge it" in hint, hint)
        head = git(shop, "rev-parse", "refs/heads/meitapo/print-two").strip()
        watches = core.pulls.views()
        report.check(
            "the watch holds the pushed commit, the method and the base",
            len(watches) == 1 and (watches[0]["head"], watches[0]["method"], watches[0]["base"], watches[0]["number"]) == (head, "rebase", "main", 7),
            str(watches),
        )
        report.check("nothing was merged by creating it", gh.merges == [], str(gh.merges))
        window.snap(shots / "merge-created.png")
        window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        window.until("!document.querySelector('.sheet')")

        # --- the settings list it, and what it waits for ------------------------------------------------
        gh.views[7] = pull_view(head, [check_run("build", "IN_PROGRESS", "")])
        core.pulls.tick()
        window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: ',', ctrlKey: true, bubbles: true }))")
        window.until("!!document.querySelector('button.item[data-s=integrations]')")
        window.ev("document.querySelector('button.item[data-s=integrations]').click()")
        window.until("!!document.querySelector('.pullrow')")
        window.until("document.querySelector('.pullrow').innerText.includes('Waiting for the checks')")
        row = rows(window)[0]
        report.check(
            "the settings list the pull request, what it waits for and its checks",
            row["num"] == "#7" and "Print two" in row["text"] and "owner/repo" in row["text"]
            and "Checks: 0 passed, 1 running, 0 failed" in row["text"], str(row),
        )
        report.check("a watched one can be merged by hand or stopped", row["buttons"] == ["Merge now", "Stop"], str(row["buttons"]))
        window.snap(shots / "merge-watching.png")

        # --- green: merged with the approved commit and the method chosen, and a popup says so -----------
        gh.views[7] = pull_view(head, [check_run("build"), check_run("lint")])
        core.pulls.tick()
        window.until("document.querySelector('.pullrow').dataset.state === 'merged'")
        window.until("!!document.querySelector('.alerts .alert.pull_merged')")
        report.check(
            "gh was told to merge that commit with the chosen method, and nothing more",
            gh.merges == [["/usr/bin/gh", "pr", "merge", "7", "--repo=owner/repo", "--rebase", f"--match-head-commit={head}"]], str(gh.merges),
        )
        report.check("a popup says it was merged", any("Pull request merged" in p and "#7 Print two" in p for p in popups(window)), str(popups(window)))
        report.check("the row says merged and offers to remove it", rows(window)[0]["buttons"] == ["Remove"] and "Merged" in rows(window)[0]["text"], str(rows(window)[0]))
        window.snap(shots / "merge-merged.png")

        # --- a failed check: a popup that says why, nothing merged ---------------------------------------
        core.pulls.watch(repo="owner/repo", number=8, url="u8", title="Break the cart", branch="b8", base="main", head=HEAD, method="squash")
        gh.views[8] = pull_view(HEAD, [check_run("build"), check_run("tests", conclusion="FAILURE")])
        core.pulls.tick()
        window.until("!!document.querySelector('.alerts .alert.pull_stopped')")
        stopped = [p for p in popups(window) if "not merged" in p]
        report.check("a popup says which pull request was not merged and why", len(stopped) == 1 and "#8 Break the cart" in stopped[0] and "checks failed" in stopped[0], str(stopped))
        failed = next(r for r in rows(window) if r["num"] == "#8")
        report.check("the row names the check that failed", "Checks failed: tests" in failed["text"], str(failed))
        report.check("nothing was merged for it", len(gh.merges) == 1, str(gh.merges))
        window.snap(shots / "merge-failed.png")
        window.ev("[...document.querySelectorAll('.pullrow')].find((r) => r.querySelector('.num').textContent.trim() === '#8').querySelector('.btn.danger').click()")
        window.until("![...document.querySelectorAll('.pullrow')].some((r) => r.querySelector('.num').textContent.trim() === '#8')")
        report.check("the user removes it from the list", [r["num"] for r in rows(window)] == ["#7"], str(rows(window)))

        # --- no checks: not merged by itself; the user's own merge asks a second time --------------------
        core.pulls.watch(repo="owner/repo", number=9, url="u9", title="Docs only", branch="b9", base="main", head=HEAD, method="merge")
        gh.views[9] = pull_view(HEAD, [])
        clock.now += merge.CHECKS_GRACE + 60
        core.pulls.tick()
        window.until("[...document.querySelectorAll('.pullrow')].some((r) => r.dataset.state === 'no_checks')")
        nine = next(r for r in rows(window) if r["num"] == "#9")
        report.check("with no checks it is not merged by itself and says so", "There are no checks" in nine["text"] and len(gh.merges) == 1, str(nine))
        report.check("it can be merged by hand", nine["buttons"] == ["Merge now", "Remove"], str(nine["buttons"]))
        window.ev("[...document.querySelectorAll('.pullrow')].find((r) => r.dataset.state === 'no_checks').querySelector('.btn:not(.danger)').click()")
        window.until("!!document.querySelector('.pullrow .btn.primary')")
        asked = next(r for r in rows(window) if r["num"] == "#9")
        report.check(
            "the first press only asks, naming the base and the method",
            len(gh.merges) == 1 and "Merge into main (method: Merge commit)" in asked["text"] and asked["buttons"] == ["Cancel", "Yes, merge"], str(asked),
        )
        window.snap(shots / "merge-asking.png")
        window.click_text(".pullrow .btn.primary", "Yes, merge")
        window.until("[...document.querySelectorAll('.pullrow')].some((r) => r.querySelector('.num').textContent.trim() === '#9' && r.dataset.state === 'merged')")
        report.check(
            "the second press merges it with its commit",
            len(gh.merges) == 2 and gh.merges[1][3:] == ["9", "--repo=owner/repo", "--merge", f"--match-head-commit={HEAD}"], str(gh.merges),
        )

        # --- a stop is silent and the watch is not looked at again -----------------------------------------
        core.pulls.watch(repo="owner/repo", number=10, url="u10", title="Slow one", branch="b10", base="main", head=HEAD, method="squash")
        gh.views[10] = pull_view(HEAD, [check_run("build", "IN_PROGRESS", "")])
        window.until("[...document.querySelectorAll('.pullrow')].some((r) => r.querySelector('.num').textContent.trim() === '#10')")
        before = len(popups(window))
        window.ev("[...document.querySelectorAll('.pullrow')].find((r) => r.querySelector('.num').textContent.trim() === '#10').querySelectorAll('.btn')[1].click()")  # "Merge now", then "Stop"
        window.until("[...document.querySelectorAll('.pullrow')].some((r) => r.querySelector('.num').textContent.trim() === '#10' && r.dataset.state === 'stopped')")
        report.check("the stopped one says it was stopped by the user", "Stopped by you" in next(r for r in rows(window) if r["num"] == "#10")["text"], "")
        settle(0.5)
        report.check("a stop by the user is silent", len(popups(window)) == before, str(popups(window)))
        gh.views[10] = pull_view(HEAD, [check_run("build")])
        core.pulls.tick()
        report.check("a stopped one is not merged", len(gh.merges) == 2, str(gh.merges))
        window.snap(shots / "merge-list.png")

        problems = window.problems()
        report.check("no content-policy or script errors in the window", problems == [], str(problems))
    finally:
        window.close()
        core.stop()
        server.shutdown()
        shutil.which = real_which
        settle(0.2)
    print(f"files and screenshots: {out}", flush=True)
    return report.finish()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="meitapo-ui-"))
    sys.exit(main(target))
