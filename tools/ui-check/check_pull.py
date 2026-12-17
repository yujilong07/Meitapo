"""Clicks through a pull request made from a feature's work in the built interface (decision 98).

The project is a real git repository (its remote reads as a github.com address and pushes go to a
bare repository next to it), a stub model server writes the draft over HTTP through the real core,
and a fake gh answers the way gh does, so nothing reaches GitHub. The checks: the menu offers the
pull request; the sheet shows the model's draft, the branch, the base and the files (the work's
file ticked, the user's own not, a secret struck out and disabled) and says in a line what will
happen; nothing is changed before the user presses create; a push that cannot go shows its reason
and keeps the work on its branch; the same sheet pressed again carries on; gh got the approved
title, branch and body; the branch is on the remote with one commit of the ticked file.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_pull.py [OUT_DIR]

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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from webkit_driver import Report, Window, settle, start_core

from meitapo.agent.changes import view
from meitapo.app.chat import Message, ToolCall
from meitapo.app.github import GithubService
from meitapo.github import cli

REMOTE = "https://github.com/owner/repo.git"
URL = "https://github.com/owner/repo/pull/7"
DRAFT = {"title": "Print two", "body": "Prints two instead of one."}
REQUEST = "Print two instead of one"


class StubModel(BaseHTTPRequestHandler):
    """Answers the draft as a model server would (one JSON answer); keeps what it was asked."""

    asked: ClassVar[list[str]] = []

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        StubModel.asked.append(json.loads(raw)["messages"][1]["content"])
        body = json.dumps({"choices": [{"message": {"content": json.dumps(DRAFT)}, "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


class FakeGh:
    """The real git; gh answers its version, its login and the pull request, and records what it got."""

    def __init__(self) -> None:
        self.pulls: list[tuple[list[str], str]] = []

    def __call__(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return cli.run(argv, stdin, timeout)
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "gh version 2.107.0 (fake)\n", "")
        if argv[1:] == ["auth", "status"]:
            return subprocess.CompletedProcess(argv, 0, "", "")
        self.pulls.append((argv, stdin))
        return subprocess.CompletedProcess(argv, 0, URL + "\n", "")


def git(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=True).stdout


def main(out: Path) -> int:
    report = Report()
    os.environ.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")  # the machine's git settings stay out
    real_which = shutil.which
    shutil.which = lambda name, *a, **k: "/usr/bin/gh" if name == "gh" else real_which(name, *a, **k)
    server = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    gh = FakeGh()
    core = start_core(out, model_url=f"http://127.0.0.1:{server.server_address[1]}", github=GithubService(runner=gh))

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
    done = core.chats.changes.apply(made.id)  # the work's change: applied, not committed
    chat.messages.append(
        Message(role="assistant", content="Done.", tool_calls=[ToolCall(id="c1", name="write_file", status="done", change=view(done))])
    )
    core.chats._save(chat)
    (shop / "mine.py").write_text("keep = 1\n")  # the user's own file
    (shop / ".env").write_text("TOKEN=1\n")  # a secret the work left there

    shots = out / "shots"
    window = Window()
    try:
        window.open(core, feature.chat_id)
        window.ev("document.querySelector('section.work header .round').click()")
        window.until("!!document.querySelector('[role=menuitem]')")
        report.check("the feature menu offers the pull request", "Open pull request" in window.labels(), str(window.labels()))
        window.click_text("[role=menuitem]", "Open pull request")

        window.until("document.querySelector('#pull-title') && document.querySelector('#pull-title').value === 'Print two'")
        report.check("the sheet shows the model's title and body", window.ev("document.querySelector('#pull-body').value") == DRAFT["body"])
        asked = StubModel.asked[-1]
        report.check(
            "the model read the request, the chosen file and its diff, and nothing of the user's own file",
            REQUEST in asked and "- app.py" in asked and "+print('two')" in asked and "mine.py" not in asked, asked[:300],
        )
        report.check("the branch is named from the title", window.ev("document.querySelector('#pull-branch').value") == "meitapo/print-two")
        report.check("the base is the remote's default branch", window.ev("document.querySelector('#pull-base').value") == "main")
        rows = window.ev(
            "[...document.querySelectorAll('.sheet .files li')].map((li) => ({"
            "path: li.querySelector('.path').textContent.trim(),"
            "ticked: li.querySelector('input').checked, disabled: li.querySelector('input').disabled}))"
        )
        report.check(
            "the work's file is ticked, the user's own is not, a secret is disabled",
            rows == [
                {"path": ".env", "ticked": False, "disabled": True},
                {"path": "app.py", "ticked": True, "disabled": False},
                {"path": "mine.py", "ticked": False, "disabled": False},
            ],
            str(rows),
        )
        plan = window.ev("document.querySelector('.sheet .plan').textContent.trim()")
        report.check(
            "one line says what will happen",
            "Branch meitapo/print-two will be made from main" in plan and "one commit of 1 files" in plan and "pull request into main" in plan,
            str(plan),
        )
        report.check(
            "nothing is changed before the user presses create",
            gh.pulls == [] and git(shop, "branch", "--list").split() == ["*", "main"], git(shop, "branch", "--list"),
        )
        window.snap(shots / "pull-sheet.png")

        window.ev("document.querySelector('#pull-title').closest('.sheet').querySelectorAll('.files input')[2].click()")  # tick mine.py
        report.check(
            "the plan counts the files ticked",
            "one commit of 2 files" in window.ev("document.querySelector('.sheet .plan').textContent"),
        )
        window.ev("document.querySelectorAll('.sheet .files input')[2].click()")  # and untick it again

        remote.rename(out / "remote-gone.git")  # GitHub cannot be reached
        window.click_text(".sheet .footer .btn.primary", "Create pull request")
        window.until("!!document.querySelector('.sheet .err')")
        shown = window.ev("document.querySelector('.sheet .err').textContent")
        report.check(
            "a push that cannot go says which branch and that the work is committed on it",
            "could not push branch meitapo/print-two" in shown and "committed on that branch" in shown
            and "does not appear to be a git repository" in shown, shown,
        )
        report.check(
            "the work is on its branch and no pull request was made",
            git(shop, "branch", "--show-current").strip() == "meitapo/print-two" and gh.pulls == [], str(gh.pulls),
        )
        window.snap(shots / "pull-push-failed.png")

        (out / "remote-gone.git").rename(remote)  # reachable again
        window.click_text(".sheet .footer .btn.primary", "Create pull request")
        address = window.until("document.querySelector('.sheet .made .url') && document.querySelector('.sheet .made .url').textContent.trim()")
        report.check("the same sheet pressed again carries on and shows the address", address == URL, str(address))
        argv = gh.pulls[0][0][1:] if gh.pulls else []
        report.check(
            "gh got the approved title, branch and base, and the body on stdin, once",
            len(gh.pulls) == 1
            and argv == ["pr", "create", "--repo=owner/repo", "--base=main", "--head=meitapo/print-two", "--title=Print two", "--body-file=-"]
            and gh.pulls[0][1] == DRAFT["body"],
            str(gh.pulls),
        )
        on_remote = subprocess.run(
            ["git", "-C", str(remote), "show", "--name-only", "--format=%s", "meitapo/print-two"], capture_output=True, text=True
        ).stdout.split()
        report.check("the branch is on the remote with one commit of the ticked file", on_remote == ["Print", "two", "app.py"], str(on_remote))
        report.check(
            "the user's own file is untouched and still theirs",
            (shop / "mine.py").read_text() == "keep = 1\n" and "?? mine.py" in git(shop, "status", "--porcelain"),
        )
        hint = window.ev("[...document.querySelectorAll('.sheet .made .hint')].map((p) => p.textContent.trim()).join(' | ')")
        report.check("the sheet says which branch the user is on", "You are on branch meitapo/print-two" in hint, str(hint))
        window.snap(shots / "pull-created.png")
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
