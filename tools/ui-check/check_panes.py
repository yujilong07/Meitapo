"""Checks the three panes of the built interface at several window sizes, and dragging the sidebar edge.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_panes.py [OUT_DIR]

A window of each size is opened with the widths the look saves (the sidebar and the list
edges). The work pane must keep 360 px wherever the window allows it, and a narrower window
scrolls sideways instead of squeezing it (decision 88). Exit code 0 when every check passes.
"""

from __future__ import annotations

import json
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


# (window width, height, interface size, saved sidebar, saved list, the widths the grid must show in the
# interface's own pixels, how far the sidebar edge is dragged in window pixels). The size setting zooms the whole page, so what the window gives (rectangles, the
# pointer) is no longer in the units CSS is told: the menus and the edges must convert it.
ZOOMED = [
    (1920, 900, 15, 180, 560, (180, 560), 40),  # the owner's: a menu near the right edge went off the window
    (1100, 700, 16, 320, 560, (274, 260), -40),  # (the sidebar is at its widest here: dragged narrower) enlarged in a small window: the panes must make room by the zoomed width
    (1180, 760, 12, 236, 336, (236, 336), 40),  # smaller: a menu placed without converting lands left of its button
]


def check_zoom(report: Report, out: Path, width: int, height: int, size: int, sidebar: int, list_width: int, shown: tuple[int, int], by: int) -> None:
    label = f"{width}x{height} size {size}"
    zoom = size / 13
    core = start_core(out / f"zoom-{size}", sidebar=sidebar, list_width=list_width, size=size)
    window = Window(width, height)
    try:
        folder = core.home / "shop"
        folder.mkdir(parents=True, exist_ok=True)
        project = core.chats.new_project(str(folder), "Shop")
        feature = core.chats.new_feature(project.id, "Two", "Print two instead of one.")
        core.chats.tasks.add(feature.chat_id, "Print two instead of one", False)
        window.open(core, feature.chat_id)
        settle(0.5)
        side, middle, work = (window.width_of("aside, nav, .sidebar"), window.width_of(".list, section.list"), window.width_of("section.work"))
        report.check(f"{label}: the work pane keeps {WORK_MIN} px of the interface", work / zoom >= WORK_MIN - 1, f"work {work / zoom:.0f} px")
        report.check(
            f"{label}: the sidebar and the list show the widths they can",
            (round(side / zoom), round(middle / zoom)) == shown, f"{side / zoom:.0f}, {middle / zoom:.0f}",
        )
        for where, button in (("task", "section.work header .round"), ("project", ".list header .round[aria-label^='Project:']")):
            check_menu(report, window, f"{label}: the {where} menu", button, zoom, out / "shots" / f"menu-{size}-{where}.png")
        drag_sidebar(report, window, side, by=by, tolerance=2.0, label=f"{label}: ")
        problems = window.problems()
        report.check(f"{label}: no content-policy or script errors", problems == [], str(problems))
    finally:
        window.close()
        core.stop()
        settle(0.2)


def check_menu(report: Report, window: Window, label: str, button: str, zoom: float, shot: Path) -> None:
    window.ev(f"document.querySelector({json.dumps(button)}).click()")
    window.until("!!document.querySelector('[role=menu]')")
    settle(0.8)  # the menu's own animation
    got = window.ev(
        f"(() => {{ const b = document.querySelector({json.dumps(button)}).getBoundingClientRect();"
        " const m = document.querySelector('[role=menu]').getBoundingClientRect();"
        " return { b: [b.left, b.right, b.bottom], m: [m.left, m.right, m.top, m.bottom], w: innerWidth, h: innerHeight }; })()"
    )
    (b_left, b_right, b_bottom), (left, right, top, bottom) = got["b"], got["m"]
    report.check(f"{label} is whole inside the window", left >= 0 and right <= got["w"] and top >= 0 and bottom <= got["h"], str(got))
    report.check(
        f"{label} opens at its button",
        abs(top - b_bottom - 6 * zoom) <= 3 and left <= b_left + 1 and right >= b_right - 1, str(got),
    )
    report.check(f"{label} offers the preview", "Preview…" in window.labels(), str(window.labels()))
    window.snap(shot)
    window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
    window.until("!document.querySelector('[role=menu]')")


def drag_sidebar(report: Report, window: Window, before: float, by: int = 40, tolerance: float = 0.0, label: str = "") -> None:
    """Drags the sidebar edge `by` px (window pixels; negative: to the left) with pointer events, as a mouse does."""
    window.ev("(() => { Element.prototype.setPointerCapture = function () {}; return true; })()")  # synthetic events have no capture
    x, y = window.ev(
        "(() => { const h = document.querySelectorAll('[role=separator]')[0].getBoundingClientRect();"
        " return [h.left + h.width / 2, h.top + 40]; })()"
    )
    window.ev(
        f"(() => {{ const el = document.querySelectorAll('[role=separator]')[0];"
        f" el.dispatchEvent(new PointerEvent('pointerdown', {{ clientX: {x}, clientY: {y}, bubbles: true, pointerId: 1, button: 0 }}));"
        f" el.dispatchEvent(new PointerEvent('pointermove', {{ clientX: {x + by}, clientY: {y}, bubbles: true, pointerId: 1 }}));"
        f" el.dispatchEvent(new PointerEvent('pointerup', {{ clientX: {x + by}, clientY: {y}, bubbles: true, pointerId: 1 }}));"
        " return true; })()"
    )
    settle(0.6)
    after = window.width_of("aside, nav, .sidebar")
    report.check(f"{label}dragging the sidebar edge {by} px moves it {by} px", abs(after - before - by) <= tolerance, f"{before:.0f} -> {after:.0f}")


def main(out: Path) -> int:
    report = Report()
    for width, height, sidebar, list_width, shown in CASES:
        check_size(report, out, width, height, sidebar, list_width, shown)
    for zoomed in ZOOMED:
        check_zoom(report, out, *zoomed)
    print(f"files and screenshots: {out}", flush=True)
    return report.finish()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="meitapo-ui-"))
    sys.exit(main(target))
