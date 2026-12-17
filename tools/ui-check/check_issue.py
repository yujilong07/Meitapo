"""Clicks through a GitHub issue made from a task in the built interface.

A stub model server answers the draft as a model would (over HTTP, through the real core), and
a fake gh answers the way gh does, so nothing reaches GitHub. The checks: the task menu offers
the issue; the sheet shows the draft and the repository; nothing is created before the user
presses create; the body reaches gh on stdin; the address of the issue is shown.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_issue.py [OUT_DIR]

OUT_DIR (a temporary folder when not given) gets the home folder, the screenshots in
OUT_DIR/shots and the core's files. Exit code 0 when every check passes.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from webkit_driver import Report, Window, settle, start_core

from meitapo.app.github import GithubService
from meitapo.review.service import FileReview, Finding, Review
from meitapo.review.source import Target

DRAFT = {"title": "Cart page", "body": "Show the items in the cart on /cart."}
URL = "https://github.com/owner/repo/issues/1"
REMOTE = "git@github.com:owner/repo.git"
TASK = "Add a cart page that lists the items"


class StubModel(BaseHTTPRequestHandler):
    """Answers a chat request with the draft, as a model server would (one JSON answer); keeps what it was asked."""

    asked: ClassVar[list[str]] = []

    def do_POST(self) -> None:
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        StubModel.asked.append(json.loads(raw)["messages"][1]["content"])
        answer = {"choices": [{"message": {"content": json.dumps(DRAFT)}, "finish_reason": "stop"}]}
        body = json.dumps(answer).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:  # keep the output to the checks
        return


class FakeGh:
    """Answers git for the remote and gh for its version, login and the issue; records what gh got."""

    def __init__(self) -> None:
        self.issues: list[tuple[list[str], str]] = []

    def __call__(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        def answer(code: int, out: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(argv, code, out, "")

        if argv[0] == "git":
            return answer(0, REMOTE + "\n")
        if argv[1:] == ["--version"]:
            return answer(0, "gh version 2.107.0 (fake)\n")
        if argv[1:] == ["auth", "status"]:
            return answer(0)
        self.issues.append((argv, stdin))
        return answer(0, URL + "\n")


def main(out: Path) -> int:
    report = Report()
    # The system's gh is the one the check's fake answers for; without it gh would be installed.
    real_which = shutil.which
    shutil.which = lambda name, *a, **k: "/usr/bin/gh" if name == "gh" else real_which(name, *a, **k)
    server = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    gh = FakeGh()
    core = start_core(out, model_url=f"http://127.0.0.1:{server.server_address[1]}", github=GithubService(runner=gh))
    shop = core.home / "shop"
    shop.mkdir(parents=True, exist_ok=True)
    project = core.chats.new_project(str(shop), "Shop")
    feature = core.chats.new_feature(project.id, "Cart", "Show the items in the cart.")
    core.chats.tasks.add(feature.chat_id, TASK, False)
    shots = out / "shots"
    window = Window()
    try:
        window.open(core, feature.chat_id)
        window.ev("document.querySelector('section.work header .round').click()")
        window.until("!!document.querySelector('[role=menuitem]')")
        report.check("the task menu offers the GitHub issue", "Create GitHub issue" in window.labels(), str(window.labels()))
        window.click_text("[role=menuitem]", "Create GitHub issue")

        window.until("document.querySelector('#issue-title') && document.querySelector('#issue-title').value === 'Cart page'")
        report.check("the sheet shows the model's title", True)
        report.check("the model was asked with the feature's title and description",
                     StubModel.asked == ["Request:\nCart\n\nShow the items in the cart."], str(StubModel.asked))
        report.check("the sheet shows the body the model wrote",
                     window.ev("document.querySelector('#issue-body').value") == DRAFT["body"])
        report.check("the sheet names the repository of the project's remote",
                     window.ev("document.querySelector('.sheet .where .repo').textContent.trim()") == "owner/repo")
        gh_line = window.ev("[...document.querySelectorAll('.sheet .hint')].map((p) => p.textContent.trim()).join(' | ')")
        report.check("the sheet says which gh it uses and its version", "GitHub CLI 2.107.0" in gh_line, str(gh_line))
        report.check("nothing is created before the user presses create", gh.issues == [], str(gh.issues))
        window.snap(shots / "issue-draft.png")

        window.set_field("#issue-title", "")
        report.check("an empty title keeps create disabled",
                     window.ev("document.querySelector('.sheet .footer .btn.primary').disabled") is True)
        window.set_field("#issue-title", "Cart page")
        report.check("a title again enables create",
                     window.ev("document.querySelector('.sheet .footer .btn.primary').disabled") is False)

        window.click_text(".sheet .footer .btn.primary", "Create issue")
        address = window.until("document.querySelector('.sheet .made .url') && document.querySelector('.sheet .made .url').textContent.trim()")
        report.check("the sheet shows the address of the issue", address == URL, str(address))
        window.click_text(".sheet .footer .btn.primary", "Close")
        window.until("!document.querySelector('.sheet')")

        # --- one finding of a review: the same sheet, one issue for that finding ----------------
        shop = core.home / "shop"
        finding = Finding(severity="bug", line=3, title="Total ignores discounts", explanation="The sum skips the discount.")
        review = Review(repo="~/shop", repo_path=str(shop), target=Target(), status="done",
                        files=[FileReview(path="shop/cart.py", status="modified", additions=1, deletions=1, patch="", findings=[finding])])
        core.add_review(review)
        window.open(core)  # the list is read when the page loads
        row = f'[data-key="review:{review.id}"]'
        window.until("!!document.querySelector(" + json.dumps(row) + ")")
        window.ev("document.querySelector(" + json.dumps(row) + ").click()")
        window.until("!!document.querySelector('.finding .btn')")
        window.click_text(".finding .btn", "GitHub issue")
        window.until("document.querySelector('#issue-title') && document.querySelector('#issue-title').value === 'Cart page'")
        report.check("a review finding's draft asks the model about that finding",
                     "Code review finding (bug) in shop/cart.py:3: Total ignores discounts" in StubModel.asked[-1], str(StubModel.asked[-1:]))
        window.snap(shots / "finding-issue-draft.png")
        window.until("[...document.querySelectorAll('.sheet .hint')].some((p) => p.textContent.includes('GitHub CLI'))")
        window.click_text(".sheet .footer .btn.primary", "Create issue")
        try:
            window.until("!!document.querySelector('.sheet .made .url')")
        except TimeoutError:
            shown = window.ev("(document.querySelector('.sheet .err') || {}).textContent || 'no error shown'")
            disabled = window.ev("document.querySelector('.sheet .footer .btn.primary') && document.querySelector('.sheet .footer .btn.primary').disabled")
            body = window.ev("(document.querySelector('.sheet .footer') || {}).textContent || ''")
            report.check("the finding's issue is made in the repository", False, "error=" + str(shown) + " disabled=" + str(disabled) + " gh_calls=" + str(len(gh.issues)) + " body=" + str(body)[:200])
            raise
        report.check("the finding's issue is made in the repository, once", len(gh.issues) == 2 and gh.issues[1][0][1:] == ["issue", "create", "--repo=owner/repo", "--title=Cart page", "--body-file=-"], str(gh.issues[1:]))
        argv = gh.issues[0][0][1:] if gh.issues else []
        report.check("gh got the approved title, the repository and the body on stdin",
                     argv == ["issue", "create", "--repo=owner/repo", "--title=Cart page", "--body-file=-"]
                     and gh.issues[0][1] == DRAFT["body"], str(gh.issues))
        window.snap(shots / "issue-created.png")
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
