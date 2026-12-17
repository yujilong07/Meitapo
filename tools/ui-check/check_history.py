"""Checks a project's git history in the built interface.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_history.py [OUT_DIR]

A repository with a branch, a merge, a tag and uncommitted changes is made in the core's home. The history is
opened from the project's menu; the graph, a commit's details and diff, the filters and the keyboard are
checked, then the look at the owner's settings (size 15, Ukrainian, dark, teal). Exit code 0 when every
check passes.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import httpx
from webkit_driver import Core, Report, Window, settle, start_core

from meitapo import history
from meitapo.app.chat import Message
from meitapo.app.events import EventBus
from meitapo.app.explainer import Explainer
from meitapo.app.github import GithubService
from meitapo.github import cli


def git(repo: Path, *args: str, when: int = 0) -> None:
    at = f"{1_760_000_000 + when * 86_400} +0000"
    env = {**os.environ, "GIT_AUTHOR_DATE": at, "GIT_COMMITTER_DATE": at, "GIT_CONFIG_GLOBAL": os.devnull}
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Ann Dev", "-c", "user.email=ann@example.com", *args],
        check=True, capture_output=True, env=env,
    )  # fmt: skip


def commit_all(repo: Path, subject: str, when: int, files: dict[str, str]) -> None:
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    git(repo, "add", "-A", when=when)
    git(repo, "commit", "-q", "-m", subject, when=when)


def make_repository(repo: Path) -> None:
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "remote", "add", "origin", "https://github.com/owner/shop.git")  # never reached
    commit_all(repo, "Start the shop", 1, {"app.py": "PRICE = 1\n", "README.md": "# Shop\n"})
    git(repo, "switch", "-q", "-c", "discounts")
    commit_all(repo, "Add discounts for regular buyers\n\nTen percent from the fifth order on.", 2,
               {"discounts.py": "def discount(orders):\n    return 0.1 if orders >= 5 else 0\n"})  # fmt: skip
    git(repo, "switch", "-q", "main")
    commit_all(repo, "Raise the price", 3, {"app.py": "PRICE = 2\n"})
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge discounts", "discounts", when=4)
    git(repo, "tag", "v1.0", when=4)
    (repo / "app.py").write_text("PRICE = 3\n")


ROWS = "document.querySelectorAll('.history .commit').length"
TITLE = "(document.querySelector('.history article h3')?.textContent || '')"
ESCAPE = "document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))"
AGAIN = "document.querySelector(\".history [aria-label='Read again']\").click()"
# each row of the pane's diff of one file: its numbers and its text
LINES = (
    "[...[...document.querySelectorAll('.history article li')].find((li) => li.textContent.includes(%s))"
    ".querySelectorAll('pre .line:not(.hunk)')].map((l) => l.dataset.nums.trim() + ' ' + l.textContent.trim())"
)


def open_history(window: Window) -> None:
    window.ev("document.querySelector(\".list header .round[aria-label^='Project:']\").click()")
    window.until("!!document.querySelector('[role=menu]')")
    window.click_text("[role=menuitem]", "Git history…")
    window.until("!!document.querySelector('.history')")


def row(window: Window, subject: str) -> None:
    window.ev(
        f"[...document.querySelectorAll('.history .commit')].find((b) => b.textContent.includes({json.dumps(subject)})).click()"
    )


def counted(reads: list[str]) -> None:
    """Every time the core reads the history or what is not committed is noted."""
    for name in ("log", "working"):
        real = getattr(history, name)

        def noted(*args, _real=real, _name=name, **kwargs):
            reads.append(_name)
            return _real(*args, **kwargs)

        setattr(history, name, noted)


def refusing(subject: str, repo: Path) -> None:
    """The commit with this subject cannot be read, the others can."""
    real = history.commit
    bad = next(c.hash for c in history.log(repo).commits if c.subject == subject)

    def commit(folder: Path, full: str):
        if full == bad:
            raise history.HistoryError("broken", "history.failed", message="broken on purpose")
        return real(folder, full)

    history.commit = commit


SAID = ("The commit ", "brings in discounts.\n\n", "- `discounts.py`: a discount ", "for regular buyers.")
BLOCK = "document.querySelector('.history article section.explanation')"
BLOCK_TEXT = f"({BLOCK}?.textContent || '')"


class Model:
    """A model server that streams its answer slowly enough to be watched; `hold`: it never finishes."""

    def __init__(self) -> None:
        self.asked: list[str] = []
        self.hold = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.content.decode())
        return httpx.Response(200, content=self.stream(self.hold))

    async def stream(self, hold: bool):
        for piece in SAID:
            yield f"data: {json.dumps({'choices': [{'delta': {'content': piece}}]})}\n\n".encode()
            await asyncio.sleep(0.3)
        if hold:
            await asyncio.sleep(60)
        yield b"data: [DONE]\n\n"


class Github(GithubService):
    """gh as the history asks it: three pull requests of the shop, naming its commits. No network."""

    def __init__(self) -> None:
        super().__init__(runner=self.answer)
        self.folder = Path()  # the shop, once it is made
        self.asked = 0

    def program(self) -> str | None:
        return "gh"

    def answer(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return cli.run(argv, stdin, timeout)
        self.asked += 1
        listed = subprocess.run(
            ["git", "-C", str(self.folder), "log", "--all", "--format=%s%x00%H"], capture_output=True, text=True, check=True
        ).stdout
        at = dict(line.split("\0") for line in listed.splitlines())

        def pull(number: int, title: str, state: str, head: str, merge: str = "", **more: object) -> dict:
            return {
                "number": number, "title": title, "state": state, "isDraft": False, "author": {"login": "ann"},
                "baseRefName": "main", "headRefName": "discounts", "headRefOid": head,
                "mergeCommit": {"oid": merge} if merge else None, "url": f"https://github.com/owner/shop/pull/{number}",
                "reviewDecision": "", "statusCheckRollup": [], "body": "", **more,
            }  # fmt: skip

        passed = [{"name": name, "status": "COMPLETED", "conclusion": "SUCCESS"} for name in ("tests", "lint")]
        pulls = [
            pull(5, "A cheaper price for the first week", "OPEN", at["Start the shop"], isDraft=True,
                 statusCheckRollup=[{"name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"}]),
            pull(4, "Gift cards", "OPEN", "d" * 40, isCrossRepository=True),
            pull(3, "Discounts for regular buyers", "MERGED", at["Add discounts for regular buyers"], at["Merge discounts"],
                 reviewDecision="APPROVED", statusCheckRollup=passed, body="Ten percent from the fifth order on."),
        ]  # fmt: skip
        return subprocess.CompletedProcess(argv, 0, json.dumps(pulls), "")


CARD = "(document.querySelector('.history article > section:not(.explanation)')?.textContent || '')"
CLICK_PULLS = "document.querySelector('.history .prs').click()"
# the list's entry of a pull request, by its number
ENTRY = "[...document.querySelectorAll('.pulls .item')].find((i) => i.textContent.includes('#%d'))"


def pull_requests(report: Report, window: Window, core: Core, github: Github) -> None:
    window.until("!!document.querySelector('.history .commit .chip')")
    marked = window.ev(
        "Object.fromEntries([...document.querySelectorAll('.history .commit')].filter((c) => c.querySelector('.chip'))"
        ".map((c) => [c.querySelector('.text').textContent, c.querySelector('.chip').textContent.trim()]))"
    )
    wanted = {"Merge discounts": "#3", "Add discounts for regular buyers": "#3", "Start the shop": "#5"}
    report.check("pull requests are marked on their last commit and their merge", marked == wanted, str(marked))
    report.check("the header counts the open ones", window.ev("document.querySelector('.history .prs b').textContent") == "2")
    window.ev(CLICK_PULLS)
    window.until("!!document.querySelector('.pulls .item')")
    report.check("all of them are listed", window.ev("document.querySelectorAll('.pulls .item').length") == 3)
    report.check(
        "one whose commits are not here says so, with its page",
        window.ev(f"{ENTRY % 4}.querySelector('button').disabled && {ENTRY % 4}.textContent.includes('From a fork')")
        and window.ev(f"{ENTRY % 4}.querySelector('a').href + ' ' + {ENTRY % 4}.querySelector('a').target")
        == "https://github.com/owner/shop/pull/4 _blank",
    )
    asked = github.asked
    core.chats.bus.publish("projects", projects=core.chats.project_views())  # as when a task writes a file
    settle(1.0)
    report.check(
        "the list stays when the project changes, and GitHub is not asked again",
        window.ev("!!document.querySelector('.pulls .item')") and github.asked == asked,
        f"asked {github.asked - asked} more",
    )
    if not window.ev("!!document.querySelector('.pulls')"):
        window.ev(CLICK_PULLS)
        window.until("!!document.querySelector('.pulls .item')")
    before = window.ev(TITLE)
    window.ev("(() => { const b = document.querySelector('.pulls button:not([disabled])'); b.focus(); b.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true })); return true; })()")
    settle(0.5)
    report.check("arrows in the list leave the chosen commit alone", window.ev(TITLE) == before, f"{before} -> {window.ev(TITLE)}")
    window.ev(ESCAPE)
    report.check("Escape closes the list, not the history", window.until("!document.querySelector('.pulls')") and window.ev("!!document.querySelector('.history')"))
    window.ev(CLICK_PULLS)
    window.until("!!document.querySelector('.pulls .item')")
    window.ev(f"{ENTRY % 3}.querySelector('button').click()")
    window.until(f"{TITLE} === 'Merge discounts' && !document.querySelector('.pulls')")
    card = window.ev(CARD)
    report.check(
        "choosing one opens its commit, with the pull request on it",
        all(part in card for part in ("merged", "#3", "discounts → main", "2 checks passed", "Review: approved", "Open on GitHub")),
        card,
    )
    row(window, "Start the shop")
    window.until(f"{TITLE} === 'Start the shop'")
    window.set_field(".history input[placeholder='Search messages']", "no such words")
    window.until("!!document.querySelector('.history .empty')")
    window.ev(CLICK_PULLS)
    window.until("!!document.querySelector('.pulls .item')")
    window.ev(f"{ENTRY % 3}.querySelector('button').click()")
    settle(1.5)
    report.check(
        "one chosen under a filter that hides it is shown",
        window.ev(TITLE) == "Merge discounts" and window.ev("document.querySelector(\".history input[placeholder='Search messages']\").value") == "",
        window.ev(TITLE),
    )
    row(window, "Start the shop")
    window.until(f"{TITLE} === 'Start the shop'")
    report.check("a check that failed is named", "1 failed: tests" in window.ev(CARD) and "draft" in window.ev(CARD), window.ev(CARD))


def end_lost(report: Report, window: Window, bus: EventBus) -> None:
    """The event that ends an explanation is dropped, as a full queue drops it."""
    real = bus._fanout

    def fanout(event: dict) -> None:
        if event["type"] == "explanation" and event["explanation"]["status"] == "done":
            bus._sequence += 1
            return
        real(event)

    bus._fanout = fanout  # type: ignore[method-assign]
    try:
        window.ev(f"{BLOCK}.querySelector('.ask').click()")
        window.until(f"{BLOCK_TEXT}.includes('regular buyers')")
        settle(1.0)
        stuck = window.ev(f"!!{BLOCK}.querySelector('.stop')")
    finally:
        bus._fanout = real  # type: ignore[method-assign]
    bus.publish("mcp", servers=[])  # the next event: the window sees one is missing
    report.check("an explanation whose end was lost is read again", stuck and window.until(f"!{BLOCK}.querySelector('.stop')"))


def explained(report: Report, window: Window, folder: Path, model: Model, bus: EventBus) -> None:
    row(window, "Merge discounts")
    window.until(f"{TITLE} === 'Merge discounts' && !!{BLOCK}?.querySelector('.ask')")
    window.ev(f"{BLOCK}.querySelector('.ask').click()")
    report.check("an explanation says the model is writing, with a stop", window.until(f"!!{BLOCK}.querySelector('.stop') && {BLOCK_TEXT}.includes('The model is writing')"))
    window.until(f"{BLOCK_TEXT}.includes('The commit')")
    report.check("its words come as they are written", not window.ev(f"{BLOCK_TEXT}.includes('regular buyers')"))
    window.until(f"!{BLOCK}.querySelector('.stop')")
    report.check("as a list, with the model and what it read", window.ev(f"{BLOCK}.querySelectorAll('.words li').length") == 1 and "qwen3-1.7b · 1 file read whole" in window.ev(BLOCK_TEXT), window.ev(BLOCK_TEXT))
    row(window, "Start the shop")
    window.until(f"{TITLE} === 'Start the shop' && {BLOCK_TEXT}.includes('Explain with the model')")
    end_lost(report, window, bus)
    row(window, "Merge discounts")
    report.check("and it is there on the way back", window.until(f"{BLOCK_TEXT}.includes('regular buyers')") and len(model.asked) == 2)

    (folder / ".env").write_text("API_KEY=hunter2\n")
    window.ev(AGAIN)
    row(window, "Not committed yet")
    window.until(f"{TITLE} === 'Not committed yet' && document.querySelector('.history article').textContent.includes('.env')")
    model.hold = True
    window.ev(f"{BLOCK}.querySelector('.ask').click()")
    window.until(f"{BLOCK_TEXT}.includes('regular buyers')")
    window.ev(f"{BLOCK}.querySelector('.stop').click()")
    report.check("stop ends it, keeping what was said", window.until(f"{BLOCK_TEXT}.includes('Stopped.') && {BLOCK_TEXT}.includes('Explain again')"))
    model.hold = False
    window.ev(f"{BLOCK}.querySelector('.ask').click()")
    window.until(f"{BLOCK_TEXT}.includes('file read whole')")
    report.check("a secret file's content is not sent", "hunter2" not in "".join(model.asked))
    report.check("and it is listed as left out", ".env · it may hold secrets" in window.ev(BLOCK_TEXT), window.ev(BLOCK_TEXT))
    window.ev(f"{BLOCK}.querySelector('details').open = true")
    window.ev(f"{BLOCK}.scrollIntoView()")
    (folder / "app.py").write_text("PRICE = 4\n")
    window.ev(AGAIN)
    report.check("uncommitted changes that moved on are said to have", window.until(f"{BLOCK_TEXT}.includes('The folder has changed since')"))
    (folder / "app.py").write_text("PRICE = 3\n")
    (folder / ".env").unlink()
    window.ev(AGAIN)
    settle(0.8)


def large_and_odd_changes(report: Report, window: Window, folder: Path) -> None:
    """Many lines, a lone carriage return, a repository inside the folder."""
    for name in ("one.txt", "two.txt"):
        (folder / name).write_text("a line of text\n" * 1_800)
    window.ev(AGAIN)
    window.until("document.querySelector('.history article').textContent.includes('two.txt')")
    row(window, "Merge discounts")
    window.until(f"{TITLE} === 'Merge discounts'")
    row(window, "Not committed yet")
    window.until(f"{TITLE} === 'Not committed yet'")
    settle(0.5)
    report.check("a big change does not open its files by itself", window.ev("!document.querySelector('.history article pre')"))
    window.ev("document.querySelector('.history .read').click()")
    window.until("!!document.querySelector('.reader pre')")
    drawn = window.ev("[...document.querySelectorAll('.reader section')].filter((s) => s.querySelector('pre')).map((s) => s.dataset.path)")
    report.check("the reader draws up to a limit", drawn == ["app.py", "one.txt"], str(drawn))
    window.ev("[...document.querySelectorAll('.reader nav button')].find((b) => b.title === 'two.txt').click()")
    settle(0.8)
    report.check("and a file asked for after it", window.ev("!!document.querySelector(\".reader section[data-path='two.txt'] pre\")"))
    window.ev(ESCAPE)
    window.until("!document.querySelector('.reader')")
    for name in ("one.txt", "two.txt"):
        (folder / name).unlink()

    (folder / "cr.py").write_bytes(b"a = 1\rb = 2\nc = 3\n")
    (folder / "vendor").mkdir()
    git(folder / "vendor", "init", "-q")
    (folder / "vendor" / "lib.py").write_text("x = 1\n")
    window.ev(AGAIN)
    window.until("document.querySelector('.history article').textContent.includes('cr.py')")
    window.ev("[...document.querySelectorAll('.history .file')].find((b) => b.textContent.includes('cr.py') && b.getAttribute('aria-expanded') !== 'true')?.click()")
    settle(0.5)
    lines = window.ev(LINES % "'cr.py'")
    report.check("a lone carriage return moves no line", len(lines) == 2 and lines[1] == "2 +c = 3", str(lines))
    window.ev("document.querySelector('.history .read').click()")
    window.until("!!document.querySelector('.reader pre')")
    names = window.ev("[...document.querySelectorAll('.reader nav .name')].map((n) => n.textContent)")
    report.check("a repository inside the folder is named", "vendor" in names, str(names))
    window.ev(ESCAPE)
    window.until("!document.querySelector('.reader')")
    (folder / "cr.py").unlink()
    shutil.rmtree(folder / "vendor")


def failed_read_under_the_reader(report: Report, window: Window) -> None:
    open_history(window)
    window.until(f"{ROWS} > 0 && !!document.querySelector('.history .read')")
    window.ev("document.querySelector('.history .read').click()")
    window.until("!!document.querySelector('.reader')")
    real = history.log

    def broken(*args, **kwargs):
        raise history.HistoryError("broken", "history.failed", message="broken on purpose")

    history.log = broken
    window.ev("window.dispatchEvent(new Event('focus'))")
    window.until("!!document.querySelector('.history .empty')")
    window.ev(ESCAPE)
    settle(0.5)
    report.check("Escape works after a failed read under the reader", window.ev("!document.querySelector('.history')"))
    history.log = real


def main(out: Path) -> int:
    report = Report()
    reads: list[str] = []
    counted(reads)
    model = Model()
    github = Github()
    core = start_core(out / "history", github=github, explainer=lambda bus: Explainer(
        bus, lambda: "http://model", lambda: ("qwen3-1.7b", 8192), root=out / "history" / "explanations",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
    ))  # fmt: skip
    window = Window(1400, 820)
    try:
        folder = core.home / "shop"
        github.folder = folder
        make_repository(folder)
        plain = core.home / "notes"
        plain.mkdir()
        project = core.chats.new_project(str(folder), "Shop")
        other = core.chats.new_project(str(plain), "Notes")
        chats = {}
        for p in (project, other):
            chat = core.chats.create(project=p.id)
            chat.messages += [Message(role="user", content="hello"), Message(role="assistant", content="Hi.", status="done")]
            chat.title = f"Hello {p.name}"
            core.chats._touch(chat)
            chats[p.id] = chat.id
        window.open(core, chats[project.id])
        open_history(window)
        window.until(f"{ROWS} > 0 && !!document.querySelector('.history article')")

        report.check("four commits and the uncommitted changes are listed", window.ev(ROWS) == 5, str(window.ev(ROWS)))
        lanes = window.ev("new Set([...document.querySelectorAll('.history .graph circle')].map((c) => c.getAttribute('cx'))).size")
        report.check("the graph draws the branch beside main", lanes == 2 and window.ev("document.querySelectorAll('.history .graph circle').length") == 5, str(lanes))
        refs = window.ev("[...document.querySelectorAll('.history .commit .ref')].map((r) => r.textContent.trim())")
        report.check("branches and the tag are named on their commits", sorted(refs) == ["discounts", "main", "v1.0"], str(refs))
        report.check("what is not committed is shown first", window.ev(TITLE) == "Not committed yet")
        report.check("its changed file is listed", "app.py" in window.ev("document.querySelector('.history article').textContent"))
        window.until("!!document.querySelector('.history article pre')")
        report.check("with its diff", "+PRICE = 3" in window.ev("document.querySelector('.history article pre').textContent"))
        marks = window.ev("[...document.querySelectorAll('.history article pre mark')].map((m) => m.textContent)")
        report.check("the words that changed are marked", marks == ["2", "3"], str(marks))
        numbers = window.ev("[...document.querySelectorAll('.history article pre [data-nums]')].map((l) => l.dataset.nums.trim())")
        report.check("lines are numbered on both sides", numbers == ["1", "1"], str(numbers))
        window.snap(out / "shots" / "history.png")

        settle(0.5)
        reads.clear()
        settle(1.5)
        report.check("an open history reads nothing by itself", reads == [], f"{len(reads)} reads in 1.5 s")
        window.ev("document.querySelector('.history .file').click()")
        window.until("!document.querySelector('.history article pre')")
        window.ev("document.querySelector(\".history [aria-label='Read again']\").click()")
        settle(0.8)
        report.check("reading again keeps a file closed", window.ev("!document.querySelector('.history article pre')"))
        window.set_field(".history input[placeholder='Search messages']", "discounts")
        window.until(f"{ROWS} === 2")
        settle(0.5)
        report.check("the pane does not show what the search left out", window.ev(TITLE) == "Merge discounts", window.ev(TITLE))
        window.ev("document.querySelectorAll('.history .parent')[0].click()")
        window.until(f"{TITLE} === 'Raise the price'")
        window.ev("document.querySelector(\".history [aria-label='Read again']\").click()")
        settle(0.8)
        report.check("a parent outside the list stays when read again", window.ev(TITLE) == "Raise the price", window.ev(TITLE))
        window.set_field(".history input[placeholder='Search messages']", "")
        window.until(f"{ROWS} === 5")

        row(window, "Merge discounts")
        window.until(f"{TITLE} === 'Merge discounts'")
        text = window.ev("document.querySelector('.history article').textContent")
        report.check("a merge shows what it brought in and both parents", "discounts.py" in text and window.ev("document.querySelectorAll('.history .parent').length") == 2)
        window.until("!!document.querySelector('.history article pre')")
        report.check("its diff", "+def discount(orders):" in window.ev("document.querySelector('.history article pre').textContent"))
        report.check("code is highlighted", window.ev("document.querySelector('.history article pre .hljs-keyword')?.textContent") == "def")

        window.ev("document.querySelector('.history .read').click()")
        report.check("the changes open over the whole window", window.until("!!document.querySelector('.reader pre')"))
        report.check(
            "with the files beside them",
            window.ev("document.querySelectorAll('.reader nav button').length") == 1
            and window.ev("document.querySelector('.reader .diffs').getBoundingClientRect().width") > 900,
        )
        window.click_text(".reader .mode button", "Side by side")
        window.until("!!document.querySelector('.reader pre .pair')")
        report.check("side by side, the old on the left and the new on the right", window.ev("document.querySelectorAll('.reader pre .pair').length") == 2)
        settle(0.5)
        saved = json.loads((out / "history" / "settings.json").read_text())["appearance"]["diff_view"]
        report.check("and the choice is kept", saved == "split", saved)
        window.snap(out / "shots" / "reader.png")
        window.click_text(".reader .mode button", "One column")
        report.check("one column again", window.until("!document.querySelector('.reader pre .pair')"))
        window.ev("document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        report.check("Escape goes back to the commit, not out", window.until(f"!document.querySelector('.reader') && {TITLE} === 'Merge discounts'"))
        window.ev("document.querySelectorAll('.history .parent')[1].click()")
        window.until(f"{TITLE} === 'Add discounts for regular buyers'")
        report.check("a parent opens that commit, with its message body", "Ten percent" in window.ev("document.querySelector('.history article').textContent"))
        window.ev("document.querySelector('.history .file').click()")
        report.check("a file's diff closes on a click", window.until("!document.querySelector('.history article pre')"))
        window.ev("document.querySelector('.history .read').click()")
        window.until("!!document.querySelector('.reader pre')")
        window.ev(ESCAPE)
        window.until("!document.querySelector('.reader')")
        settle(0.3)
        report.check("leaving the reader finds the commit as it was left", window.ev("!document.querySelector('.history article pre')"))

        window.ev("document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }))")
        report.check("arrows move through the commits", window.until(f"{TITLE} === 'Start the shop'"))
        window.ev("document.querySelector('.history .file').dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp', bubbles: true }))")
        settle(0.3)
        report.check("but not from the commit's pane, where they scroll", window.ev(TITLE) == "Start the shop")

        window.set_field(".history input[placeholder='Search messages']", "discounts")
        window.until(f"{ROWS} === 2")
        report.check("a search lists what it finds, with no graph", window.ev("!document.querySelector('.history .graph')"))
        window.set_field(".history input[placeholder='Search messages']", "")
        window.until(f"{ROWS} === 5")
        window.set_field(".history input[placeholder='File or folder']", "app.py")
        window.until(f"{ROWS} === 2")
        report.check("a file's history keeps its graph", window.ev("!!document.querySelector('.history .graph')"))
        window.set_field(".history input[placeholder='File or folder']", "")
        window.ev("(() => { const s = document.querySelector('.history select'); s.value = 'discounts'; s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()")
        report.check("one branch can be shown alone", window.until(f"{ROWS} === 2"))

        window.ev("(() => { const s = document.querySelector('.history select'); s.value = ''; s.dispatchEvent(new Event('change', { bubbles: true })); return true; })()")
        window.until(f"{ROWS} === 5")
        refusing("Raise the price", folder)
        row(window, "Raise the price")
        settle(0.8)
        report.check(
            "a commit that cannot be read leaves the list",
            window.ev(ROWS) == 5 and "broken on purpose" in window.ev("document.querySelector('.history .side')?.textContent || ''"),
            str(window.ev(ROWS)),
        )
        (folder / "big.txt").write_text("a line of text\n" * 20_000)
        history.MOST_FILES = 1
        window.ev("document.querySelector(\".history [aria-label='Read again']\").click()")
        window.until(f"{ROWS} === 5 && document.querySelector('.history .commit .author').textContent.includes('2')")
        row(window, "Not committed yet")
        window.until(f"{TITLE} === 'Not committed yet'")
        settle(0.5)
        report.check("files past the limit are counted", "1 more file" in window.ev("document.querySelector('.history article').textContent"))
        history.MOST_FILES = 1000
        window.ev("document.querySelector(\".history [aria-label='Read again']\").click()")
        window.until("document.querySelector('.history article').textContent.includes('big.txt')")
        window.ev("[...document.querySelectorAll('.history .file')].find((b) => b.textContent.includes('big.txt') && b.getAttribute('aria-expanded') !== 'true')?.click()")
        settle(0.3)
        report.check("a file too big is said to be", "Too big to show here" in window.ev("document.querySelector('.history article').textContent"))
        window.ev("document.querySelector('.history .read').click()")
        window.until("!!document.querySelector('.reader')")
        listed = window.ev("[...document.querySelectorAll('.reader nav button')].find((b) => b.title === 'big.txt').textContent")
        report.check("the reader claims no lines for it", "+0" not in listed, listed)
        window.ev(ESCAPE)
        window.until("!document.querySelector('.reader')")
        (folder / "big.txt").unlink()

        pull_requests(report, window, core, github)
        explained(report, window, folder, model, core.chats.bus)
        large_and_odd_changes(report, window, folder)

        window.ev(ESCAPE)
        report.check("Escape goes back", window.until("!document.querySelector('.history')"))
        failed_read_under_the_reader(report, window)

        window.open(core, chats[other.id])
        open_history(window)
        window.until("!!document.querySelector('.history .empty')")
        report.check("a folder without git says so", "not a git repository" in window.ev("document.querySelector('.history .empty').textContent"))
        settle(0.5)
        report.check("and offers no pull requests", not window.ev("!!document.querySelector('.history .prs')"))
        problems = window.problems()
        report.check("no content-policy or script errors", problems == [], str(problems))

        # the owner's look: size 15 zooms the page; Ukrainian, dark, teal
        look = {"appearance": {"language": "uk", "theme": "dark", "accent": "teal", "size": 15}}
        (out / "history" / "settings.json").write_text(json.dumps(look))
        window.open(core, chats[project.id])
        window.ev("document.querySelector(\".list header .round[aria-label^='Проєкт']\").click()")
        window.until("!!document.querySelector('[role=menu]')")
        window.click_text("[role=menuitem]", "Історія git…")
        window.until("!!document.querySelector('.history article')")
        row(window, "Merge discounts")
        window.until(f"{TITLE} === 'Merge discounts'")
        settle(0.5)
        inside = window.ev(
            "(() => { const h = document.querySelector('.history header'); const s = document.querySelector('.history .side').getBoundingClientRect();"
            " return h.scrollWidth <= h.clientWidth + 1 && s.right <= innerWidth + 1 && s.width > 300; })()"
        )
        report.check("at size 15 the header and the details fit the window", inside)
        window.ev(f"{BLOCK}.querySelector('.ask').click()")
        window.until(f"{BLOCK_TEXT}.includes('regular buyers') && !{BLOCK}.querySelector('.stop')")
        fits = window.ev(f"(() => {{ const s = {BLOCK}; return s.scrollWidth <= s.clientWidth + 1; }})()")
        report.check("and the explanation, in the interface's language", fits and "Пояснити знову" in window.ev(BLOCK_TEXT), window.ev(BLOCK_TEXT))
        window.snap(out / "shots" / "history-uk-dark-15.png")
        window.ev(CLICK_PULLS)
        window.until("!!document.querySelector('.pulls .item')")
        settle(0.5)
        report.check(
            "the list of pull requests stays inside the window",
            window.ev("(() => { const r = document.querySelector('.pulls').getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.bottom <= innerHeight; })()"),
        )
        window.snap(out / "shots" / "pulls-uk-dark-15.png")
        window.ev(ESCAPE)
        window.until("!document.querySelector('.pulls')")
        window.ev("document.querySelector('.history .read').click()")
        window.until("!!document.querySelector('.reader pre')")
        window.click_text(".reader .mode button", "Поруч")
        window.until("!!document.querySelector('.reader pre .pair')")
        settle(0.5)
        fits = window.ev("(() => { const d = document.querySelector('.reader .diffs'); return d.scrollWidth <= d.clientWidth + 1 && d.getBoundingClientRect().right <= innerWidth + 1; })()")
        report.check("side by side fits there too", fits)
        window.snap(out / "shots" / "reader-uk-dark-15.png")
        problems = window.problems()
        report.check("no errors there either", problems == [], str(problems))
    finally:
        window.close()
        core.stop()
        settle(0.2)
    return report.finish()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(main(Path(sys.argv[1]).resolve()))
    with tempfile.TemporaryDirectory(prefix="meitapo-ui-", dir="/var/tmp") as folder:
        sys.exit(main(Path(folder)))
