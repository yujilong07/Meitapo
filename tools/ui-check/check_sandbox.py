"""Shows which sandbox a command ran in, and the guard's risks, on its card in the built
interface (decisions 93 and 94).

A chat is seeded with command cards as the core keeps them: one that ran in a sandbox, one that
ran without it because bubblewrap was missing, and one the guard found a risk in (asked each
time). The checks: the cards say so, the reasons come from the codes (translated by the
interface), nothing else on the page is broken, and the screenshot is kept.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_sandbox.py [OUT_DIR]

OUT_DIR (a temporary folder when not given) gets the home folder and the screenshot in
OUT_DIR/shots. Exit code 0 when every check passes.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from webkit_driver import Report, Window, settle, start_core

from meitapo.app.chat import CommandView, Message, ToolCall


def command_message(command: str, sandbox: str, code: str = "", risks: list[str] | None = None) -> Message:
    view = CommandView(
        command=command, cwd="~/shop", status="done", exit_code=0, output="ok\n", sandbox=sandbox,
        sandbox_code=code, seconds=1.2, risks=risks or [],
    )  # fmt: skip
    call = ToolCall(id=f"call-{command}", name="run_command", status="done", approved="once", command=view)
    return Message(role="assistant", content="Done.", tool_calls=[call])


def main(out: Path) -> int:
    report = Report()
    core = start_core(out)
    chat = core.chats.create()
    chat.messages += [
        Message(role="user", content="Run the tests."),
        command_message("pytest -q", "on"),
        command_message("make", "off", "sandbox.missing"),
        command_message("rm -rf build", "on", risks=["deletes", "sends"]),
    ]
    core.chats._save(chat)
    window = Window()
    try:
        window.open(core, chat.id)
        window.until("document.body.innerText.includes('in a sandbox')", timeout=20)
        text = window.ev("document.body.innerText")
        report.check("the command that ran in a sandbox says so", "in a sandbox" in text, "")
        report.check(
            "the command without one says so and gives the reason from its code",
            "without a sandbox" in text and "Bubblewrap (bwrap) is not installed" in text,
            text[:200],
        )
        report.check(
            "a command with a risk says it is asked each time, and names the risks",
            "asked each time: deletes files, sends data out" in text,
            text[:200],
        )
        window.snap(out / "shots" / "sandbox-cards.png")
        problems = window.problems()
        report.check("no script or content errors in the window", problems == [], str(problems))
    finally:
        window.close()
        core.stop()
        settle(0.2)
    print(f"files and screenshots: {out}", flush=True)
    return report.finish()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="meitapo-ui-"))
    sys.exit(main(target))
