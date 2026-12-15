"""Checks the three panes of the built interface at several window sizes, and dragging the sidebar edge.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_panes.py [OUT_DIR]

A window of each size is opened with the widths the look saves (the sidebar and the list
edges). The work pane must keep 360 px wherever the window allows it, and a narrower window
scrolls sideways instead of squeezing it (decision 88). Exit code 0 when every check passes.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from webkit_driver import Report, Window, settle, start_core

from meitapo.app.chat import Message

WORK_MIN = 360

# (window width, height, saved sidebar width, saved list width, the widths the grid must show)
CASES = [
    (1180, 760, 236, 336, (236, 336)),  # the default window
    (860, 580, 236, 336, (236, 264)),  # the minimum window size the desktop asks for
    (860, 580, 320, 560, (240, 260)),  # the largest saved widths: the sidebar gives way first
    (600, 580, 236, 336, (180, 260)),  # narrower than the minimum: the page scrolls
]


def check_size(report: Report, out: Path, width: int, height: int, sidebar: int, list_width: int, shown: tuple[int, int]) -> None:
    label = f"{width}x{height} sidebar {sidebar} list {list_width}"
    core = start_core(out / f"{width}-{sidebar}-{list_width}", sidebar=sidebar, list_width=list_width)
    window = Window(width, height)
    try:
        core_chat = core.chats.create()
        core_chat.messages.append(Message(role="user", content="a question"))
        core.chats._touch(core_chat)
        window.open(core, core_chat.id)
        side, middle, work = (
            window.width_of("aside, nav, .sidebar"),
            window.width_of(".list, section.list"),
            window.width_of("section.work"),
        )
        print(f"{label}: sidebar {side:.0f}, list {middle:.0f}, work {work:.0f} px", flush=True)
        report.check(f"{label}: the work pane keeps {WORK_MIN} px", work >= WORK_MIN, f"work {work:.0f} px")
        report.check(f"{label}: the sidebar and the list show the widths they can", (side, middle) == shown, f"{side:.0f}, {middle:.0f}")
        window.snap(out / "shots" / f"panes-{width}-{sidebar}-{list_width}.png")
        if width == 1180:
            drag_sidebar(report, window, side)
        problems = window.problems()
        report.check(f"{label}: no content-policy or script errors", problems == [], str(problems))
    finally:
        window.close()
        core.stop()
        settle(0.2)


def drag_sidebar(report: Report, window: Window, before: float) -> None:
    """Drags the sidebar edge 40 px to the right with pointer events, as a mouse does."""
    window.ev("(() => { Element.prototype.setPointerCapture = function () {}; return true; })()")  # synthetic events have no capture
    x, y = window.ev(
        "(() => { const h = document.querySelectorAll('[role=separator]')[0].getBoundingClientRect();"
        " return [h.left + h.width / 2, h.top + 40]; })()"
    )
    window.ev(
        f"(() => {{ const el = document.querySelectorAll('[role=separator]')[0];"
        f" el.dispatchEvent(new PointerEvent('pointerdown', {{ clientX: {x}, clientY: {y}, bubbles: true, pointerId: 1, button: 0 }}));"
        f" el.dispatchEvent(new PointerEvent('pointermove', {{ clientX: {x + 40}, clientY: {y}, bubbles: true, pointerId: 1 }}));"
        f" el.dispatchEvent(new PointerEvent('pointerup', {{ clientX: {x + 40}, clientY: {y}, bubbles: true, pointerId: 1 }}));"
        " return true; })()"
    )
    settle(0.6)
    after = window.width_of("aside, nav, .sidebar")
    report.check("dragging the sidebar edge 40 px widens the sidebar", after == before + 40, f"{before:.0f} -> {after:.0f}")


def main(out: Path) -> int:
    report = Report()
    for width, height, sidebar, list_width, shown in CASES:
        check_size(report, out, width, height, sidebar, list_width, shown)
    print(f"files and screenshots: {out}", flush=True)
    return report.finish()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="meitapo-ui-"))
    sys.exit(main(target))
