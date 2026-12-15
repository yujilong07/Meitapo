"""Clicks through the task menus, the run-next queue and a project's memory in the built interface.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_projects.py [OUT_DIR]

OUT_DIR (a temporary folder when not given) gets the home folder, the screenshots in
OUT_DIR/shots and the core's files. Exit code 0 when every check passes.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

from webkit_driver import Report, Window, settle, start_core

from meitapo.app.chat import Message

MENU_ITEMS_OF_A_TASK = {"Rename", "New task with this text…", "Open folder", "Delete task…"}
REMOVED_FROM_THE_TASK_MENU = {"Copy the answer", "Stop", "Continue in a new task", "Remove from the queue"}
MEMORY_BEFORE = "- Tests: run pytest -q\n- Old fact to delete\n"
MEMORY_AFTER = "- Tests: run pytest -q\n"


def seed(core, out: Path) -> dict:
    """A project with a memory and a skill, and three chats whose tasks wait in the queue."""
    shop = core.home / "shop"
    (shop / ".meitapo" / "skills").mkdir(parents=True)
    (shop / ".meitapo" / "memory.md").write_text(MEMORY_BEFORE)
    (shop / ".meitapo" / "skills" / "release.md").write_text("# Release\nTag, build and upload.\n")
    chats = core.chats
    project = chats.new_project(str(shop), "Shop")
    first, second, third = (chats.create(project=project.id) for _ in range(3))
    first.messages.append(Message(role="user", content="earlier question"))
    chats._touch(first)
    tasks = {
        "one": chats.tasks.add(first.id, "one", False),
        "two": chats.tasks.add(second.id, "two", False),
        "three": chats.tasks.add(third.id, "three", False),
    }
    return {"project": project, "chats": (first, second, third), "tasks": tasks, "memory": shop / ".meitapo" / "memory.md"}


def queue_head(core) -> str:
    return core.chats.tasks.queued()[0].id


def main(out: Path) -> int:
    report = Report()
    core = start_core(out)
    seeded = seed(core, out)
    first, second, third = seeded["chats"]
    tasks = seeded["tasks"]
    window = Window()
    shots = out / "shots"
    try:
        # --- the task menu of the first task, the first in the queue -------------------------
        window.open(core, first.id)
        window.ev("document.querySelector('section.work header .round').click()")
        window.until("!!document.querySelector('[role=menuitem]')")
        menu = window.labels()
        report.check("task menu offers rename, a new task with this text, open folder, delete",
                     MENU_ITEMS_OF_A_TASK <= set(menu), str(menu))
        report.check("task menu no longer repeats copy, stop, continue or cancel",
                     not (REMOVED_FROM_THE_TASK_MENU & set(menu)), str(menu))
        report.check("the first task of the queue has no run-next item", "Run next" not in menu, str(menu))
        window.snap(shots / "task-menu.png")
        window.click_text("[role=menuitem]", "Open folder")
        report.check("open folder reaches the core's opener with the project folder",
                     _wait(lambda: core.opened == [(core.home / "shop").resolve()]), str(core.opened))

        # --- a new task with the chat's earlier request ----------------------------------------
        window.ev("document.querySelector('section.work header .round').click()")
        window.until("!!document.querySelector('[role=menuitem]')")
        window.click_text("[role=menuitem]", "New task with this text…")
        window.until("!!document.querySelector('.sheet textarea') && document.querySelector('.sheet textarea').value === 'earlier question'")
        report.check("new task starts with the chat's earlier request", True)
        window.snap(shots / "new-task-with-text.png")
        window.click_text(".sheet .footer .btn", "Cancel")
        window.until("!document.querySelector('.sheet')")

        # --- run next from the menu of the second task ------------------------------------------
        window.open(core, second.id)
        window.ev("document.querySelector('section.work header .round').click()")
        window.until("!!document.querySelector('[role=menuitem]')")
        report.check("a waiting task that is not first can be put next", "Run next" in window.labels(), str(window.labels()))
        window.click_text("[role=menuitem]", "Run next")
        report.check("run next puts the second task first in the core's queue",
                     _wait(lambda: queue_head(core) == tasks["two"].id), str([t.number for t in core.chats.tasks.queued()]))

        # --- run next from the queued card of the third task ------------------------------------
        window.open(core, third.id)
        window.until("[...document.querySelectorAll('.card.quiet .acts .btn')].some((b) => b.textContent.trim() === 'Next')")
        buttons = window.ev("[...document.querySelectorAll('.card.quiet .acts .btn')].map((b) => b.textContent.trim())")
        report.check("a queued card offers run next when it is not first", "Next" in buttons, str(buttons))
        window.click_text(".card.quiet .acts .btn", "Next")
        report.check("the card's run next puts the third task first in the core's queue",
                     _wait(lambda: queue_head(core) == tasks["three"].id), str([t.number for t in core.chats.tasks.queued()]))
        window.until("![...document.querySelectorAll('.card.quiet .acts .btn')].some((b) => b.textContent.trim() === 'Next')")
        report.check("a task that is first in the queue offers no run next", True)
        window.snap(shots / "queued-card.png")

        # --- the project menu and the project's memory ------------------------------------------
        window.open(core, first.id)
        project_menu = "button[title^='Project:'], button[title^='Проєкт:']"
        window.until(f"!!document.querySelector(\"{project_menu}\")")
        window.ev(f"document.querySelector(\"{project_menu}\").click()")
        window.until("!!document.querySelector('[role=menuitem]')")
        menu_p = window.labels()
        report.check("project menu offers project memory, open folder, review, rename and remove",
                     {"Project memory…", "Open folder", "Review changes…", "Rename", "Remove project…"} <= set(menu_p), str(menu_p))
        report.check("project menu no longer offers writing AGENTS.md", not any("AGENTS" in x for x in menu_p), str(menu_p))
        window.click_text("[role=menuitem]", "Project memory…")
        window.until("!!document.querySelector('.sheet textarea') && document.querySelector('.sheet textarea').value.includes('Old fact')")
        report.check("the memory sheet shows the project's memory file", True)
        report.check("the memory sheet lists the project's skills",
                     bool(window.until("[...document.querySelectorAll('.skills li')].some((li) => li.textContent.includes('release'))")))
        window.snap(shots / "memory-sheet.png")
        report.check("save is disabled until the text changes",
                     window.ev("document.querySelector('.sheet .footer .btn.primary').disabled") is True)
        window.set_field(".sheet textarea", MEMORY_AFTER)
        window.until("!document.querySelector('.sheet .footer .btn.primary').disabled")
        window.ev("document.querySelector('.sheet .footer .btn.primary').click()")
        window.until("document.querySelector('.sheet .footer .btn.primary').disabled")
        report.check("saving writes the memory file in the project",
                     seeded["memory"].read_text() == MEMORY_AFTER, repr(seeded["memory"].read_text()))
        window.set_field(".sheet textarea", "kept\n")
        window.ev("document.querySelector('.sheet textarea').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', ctrlKey: true, bubbles: true }))")
        window.until("document.querySelector('.sheet .footer .btn.primary').disabled")
        report.check("ctrl+enter saves the memory too", seeded["memory"].read_text() == "kept\n", repr(seeded["memory"].read_text()))
        window.set_field(".sheet textarea", "unsaved")
        window.ev("document.querySelector('.sheet .footer .btn:not(.primary)').click()")
        window.until("document.querySelector('.sheet textarea').value === 'kept\\n'")
        report.check("discard changes puts back the saved memory", True)
        window.snap(shots / "memory-after-save.png")
        problems = window.problems()
        report.check("no content-policy or script errors in the window", problems == [], str(problems))
    finally:
        window.close()
        core.stop()
        settle(0.2)
    print(f"files and screenshots: {out}", flush=True)
    return report.finish()


def _wait(predicate, timeout: float = 8.0) -> bool:
    """The core answers a click on its own thread: wait for the state it changes."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="meitapo-ui-"))
    sys.exit(main(target))
