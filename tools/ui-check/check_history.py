"""Checks a project's git history in the built interface.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_history.py [OUT_DIR]

A repository with a branch, a merge, a tag and uncommitted changes is made in the core's home. The history is
opened from the project's menu; the graph, a commit's details and diff, the filters and the keyboard are
checked, then the look at the owner's settings (size 15, Ukrainian, dark, teal). Exit code 0 when every
check passes.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from webkit_driver import Report, Window, settle, start_core

from meitapo.app.chat import Message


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


def open_history(window: Window) -> None:
    window.ev("document.querySelector(\".list header .round[aria-label^='Project:']\").click()")
    window.until("!!document.querySelector('[role=menu]')")
    window.click_text("[role=menuitem]", "Git history…")
    window.until("!!document.querySelector('.history')")


def row(window: Window, subject: str) -> None:
    window.ev(
        f"[...document.querySelectorAll('.history .commit')].find((b) => b.textContent.includes({json.dumps(subject)})).click()"
    )


def main(out: Path) -> int:
    report = Report()
    core = start_core(out / "history")
    window = Window(1400, 820)
    try:
        folder = core.home / "shop"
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
        window.snap(out / "shots" / "history.png")

        row(window, "Merge discounts")
        window.until(f"{TITLE} === 'Merge discounts'")
        text = window.ev("document.querySelector('.history article').textContent")
        report.check("a merge shows what it brought in and both parents", "discounts.py" in text and window.ev("document.querySelectorAll('.history .parent').length") == 2)
        window.until("!!document.querySelector('.history article pre')")
        report.check("its diff", "+def discount(orders):" in window.ev("document.querySelector('.history article pre').textContent"))
        window.ev("document.querySelectorAll('.history .parent')[1].click()")
        window.until(f"{TITLE} === 'Add discounts for regular buyers'")
        report.check("a parent opens that commit, with its message body", "Ten percent" in window.ev("document.querySelector('.history article').textContent"))
        window.ev("document.querySelector('.history .file').click()")
        report.check("a file's diff closes on a click", window.until("!document.querySelector('.history article pre')"))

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

        window.ev("document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        report.check("Escape goes back", window.until("!document.querySelector('.history')"))

        window.open(core, chats[other.id])
        open_history(window)
        window.until("!!document.querySelector('.history .empty')")
        report.check("a folder without git says so", "not a git repository" in window.ev("document.querySelector('.history .empty').textContent"))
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
        window.snap(out / "shots" / "history-uk-dark-15.png")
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
