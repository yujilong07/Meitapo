"""Shows what a request's commands last showed, under the model's closing words (lib/feed.ts outcomeOf).

A chat is seeded with the cards of a request as the core keeps them: commands that ended with an error (a
server that was stopped, a build that exited 1), one that failed and was run again and passed (it must not be
listed), one command run twice with the same text (counts once), and closing words that say more than that. The
checks: the card lists the commands whose last run ended with an error, with their code and last line; the one
that passed later is not there; with more than four, the rest are counted; a request whose commands all passed
has no card. The screenshots are kept at the interface sizes 13 and 15, in English and in Ukrainian, light and dark.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_outcome.py [OUT_DIR]

OUT_DIR (a temporary folder when not given) gets the home folder and the screenshots in OUT_DIR/shots. Exit code 0
when every check passes.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from webkit_driver import Report, Window, settle, start_core

from meitapo.app.chat import CommandView, Message, ToolCall


def run(command: str, *, code: int | None, output: str, name: str = "run_command") -> Message:
    """One step of the model: a command and how it ended (code None: it did not end, it was stopped)."""
    view = CommandView(
        command=command, cwd="~/deskflow", status="timeout" if code is None else "done", exit_code=code,
        output=output, seconds=1.4, sandbox="on",
    )  # fmt: skip
    call = ToolCall(
        id=f"call-{abs(hash((command, output)))}", name=name, status="error" if code != 0 else "done",
        approved="once", command=view,
    )  # fmt: skip
    return Message(role="assistant", content="", tool_calls=[call])


def failing_request() -> list[Message]:
    return [
        Message(role="user", content="Bring the project to a working state."),
        run("docker compose up --build -d", code=1, output="Image deskflow-app Building\nfailed to update builder last activity time: read-only file system\n"),
        run("pytest -q", code=1, output="FAILED tests/test_booking.py::test_credits - AssertionError\n1 failed, 3 passed\n"),
        run("pytest -q", code=1, output="FAILED tests/test_booking.py::test_credits - AssertionError\n1 failed, 3 passed\n"),  # again: counts once
        run("pip install email-validator", code=1, output="ERROR: no matching distribution\n"),
        run("pip install email-validator", code=0, output="Successfully installed email-validator\n"),  # passed later
        run("uvicorn app.main:app --port 8000", code=None, output="INFO:     Uvicorn running on http://127.0.0.1:8000\n"),
        run("curl -s http://localhost:8000/health", code=7, output="curl: (7) Failed to connect to localhost port 8000\n"),
        run("docker compose config", code=0, output="services: {}\n"),
        Message(role="assistant", content="The project works: the server is running and the containers are up."),
    ]


def many_failures() -> list[Message]:
    steps = [Message(role="user", content="Run the checks.")]
    steps += [run(f"make step-{n}", code=2, output=f"make: *** [step-{n}] Error 2\n") for n in range(1, 8)]
    return [*steps, Message(role="assistant", content="Done.")]


def passing_request() -> list[Message]:
    return [
        Message(role="user", content="Run the tests."),
        run("pytest -q", code=0, output="4 passed\n"),
        Message(role="assistant", content="All tests pass."),
    ]


def look(root: Path, language: str, theme: str, size: int) -> None:
    (root / "settings.json").write_text(json.dumps({"appearance": {
        "language": language, "theme": theme, "size": size, "sidebar_width": 236, "list_width": 336,
    }}))  # fmt: skip


def cards(window: Window) -> list[str]:
    return window.ev("[...document.querySelectorAll('.card.out')].map((c) => c.innerText)") or []


def main(out: Path) -> int:
    report = Report()
    for language, theme, size in (("en", "light", 13), ("uk", "dark", 15)):
        core = start_core(out / f"{language}-{size}", size=size)
        look(out / f"{language}-{size}", language, theme, size)
        failing, many, passing = core.chats.create(), core.chats.create(), core.chats.create()
        failing.messages += failing_request()
        many.messages += many_failures()
        passing.messages += passing_request()
        for chat in (failing, many, passing):
            core.chats._save(chat)
        window = Window()
        label = f"{language} size {size} {theme}"
        try:
            window.open(core, failing.id)
            window.until("document.querySelectorAll('.card.out').length > 0", timeout=20)
            [text] = cards(window)
            report.check(f"{label}: the card lists the failing commands with their codes",
                         "docker compose up --build -d" in text and "pytest -q" in text and "curl -s" in text, text)
            report.check(f"{label}: a command run twice with the same text is listed once", text.count("pytest -q") == 1, text)
            report.check(f"{label}: a command that passed on a later run is not listed", "pip install" not in text, text)
            report.check(f"{label}: a command that passed is not listed", "docker compose config" not in text, text)
            report.check(f"{label}: the last line of the output is shown", "read-only file system" in text and "(7) Failed to connect" in text, text)
            stopped = "зупинено" if language == "uk" else "stopped"
            report.check(f"{label}: a stopped server says it did not end", stopped in text, text)
            report.check(f"{label}: the words of the model are still there", window.ev(
                "document.body.innerText.includes('The project works')") is True, "")
            fits = window.ev("(() => { const c = document.querySelector('.card.out'); return c.scrollWidth <= c.clientWidth + 1; })()")
            report.check(f"{label}: the card does not overflow", fits is True, str(fits))
            window.snap(out / "shots" / f"outcome-{language}-{size}-{theme}.png")

            window.open(core, many.id)
            window.until("document.querySelectorAll('.card.out').length > 0", timeout=20)
            [text] = cards(window)
            shown = sum(f"make step-{n}" in text for n in range(1, 8))
            more = ("ще 3" if language == "uk" else "3 more") in text
            report.check(f"{label}: at most four are listed, the rest are counted", shown == 4 and more, text)
            window.snap(out / "shots" / f"outcome-many-{language}-{size}-{theme}.png")

            window.open(core, passing.id)
            window.until("document.body.innerText.includes('All tests pass')", timeout=20)
            report.check(f"{label}: a request whose commands passed has no card", cards(window) == [], str(cards(window)))
            problems = window.problems()
            report.check(f"{label}: no script or content errors in the window", problems == [], str(problems))
        finally:
            window.close()
            core.stop()
            settle(0.2)
    print(f"files and screenshots: {out}", flush=True)
    return report.finish()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="meitapo-ui-"))
    sys.exit(main(target))
