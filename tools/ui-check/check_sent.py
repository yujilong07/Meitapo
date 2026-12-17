"""Checks the "What the model saw" panel in the built interface (decision 120).

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_sent.py [OUT_DIR]

The gate every request to the model passes is given a few requests: one with a token in a tool's output, one with a
password in an address, one clean, one for a commit's explanation, and two times the model asked for a project's
`.env`. The panel is opened from the palette and from the settings (the access section): the notes that hid
something or kept a file back first, all the requests on the other tab, the chat's own title, a note that arrives
while it is open, and that no secret is anywhere on the page. Then the owner's look (size 15, Ukrainian, dark, teal).
Exit code 0 when every check passes.
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from webkit_driver import Report, Window, settle, start_core

from meitapo import tomodel
from meitapo.app.chat import Message

TOKEN = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
PASSWORD = "hunter2-real-password"
ROWS = "document.querySelectorAll('.sent .row').length"
PAGE = "document.querySelector('.sent').textContent"
ESCAPE = "document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))"


def request(*messages: dict) -> dict:
    return {"messages": list(messages), "stream": True}


def open_from_palette(window: Window, label: str) -> None:
    window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'k', ctrlKey: true, bubbles: true }))")
    window.until("!!document.querySelector('[role=option]')")
    window.click_text("[role=option]", label)
    window.until("!!document.querySelector('.sent')")


def main(out: Path) -> int:
    report = Report()
    window = Window(1400, 820)
    core = None
    gate = tomodel.Gate(out / "sent.jsonl")
    tomodel.configure(gate)
    try:
        core = start_core(out / "sent")
        folder = out / "shop"
        folder.mkdir(parents=True)
        project = core.chats.new_project(str(folder), "Shop")
        chat = core.chats.create(project=project.id)
        chat.messages += [Message(role="user", content="hello"), Message(role="assistant", content="Hi.", status="done")]
        chat.title = "Fix the login page"
        core.chats._touch(chat)

        gate.outgoing(request({"role": "user", "content": "Fix the login page"}), "step", chat.id)
        gate.outgoing(request({"role": "tool", "content": f"GITHUB_TOKEN={TOKEN}"}), "step", chat.id)
        gate.withheld("read", "~/shop/.env", chat.id)
        gate.outgoing(request({"role": "tool", "content": f"connect postgres://app:{PASSWORD}@db/shop"}), "question")
        gate.outgoing(request({"role": "user", "content": "explain the commit"}), "explain")
        gate.withheld("write", "~/shop/.env", chat.id)

        window.open(core, chat.id)
        open_from_palette(window, "What went to the model…")
        window.until(f"{ROWS} === 4")
        text = window.ev(PAGE)
        report.check("the panel is titled and says what is hidden", "What the model saw" in text and "[hidden: …]" in text, text[:120])
        report.check("it lists first the notes where something was hidden or kept back", window.ev(ROWS) == 4, str(window.ev(ROWS)))
        report.check("a refusal names the file the model asked for", "asked to read ~/shop/.env" in text and "asked to write ~/shop/.env" in text, text)
        report.check("a request that hid a token says so by its kind", "hidden: token" in text, text)
        report.check("a request that hid a password says so", "hidden: password" in text, text)
        report.check("the chat's own title is shown", "Fix the login page" in text, text)
        report.check("no secret is on the page", TOKEN not in window.ev("document.body.innerText") and PASSWORD not in window.ev("document.body.innerText"))
        report.check("what is not shown is said: it finds only the obvious", "finds only the obvious" in text, text)
        window.snap(out / "shots" / "sent-protected.png")

        window.click_text(".sent [role=radio]", "All requests")
        window.until(f"{ROWS} === 6")
        report.check("all the requests are listed on the other tab", window.ev(ROWS) == 6 and "A commit explained" in window.ev(PAGE) and "A short question" in window.ev(PAGE), str(window.ev(ROWS)))
        window.snap(out / "shots" / "sent-all.png")

        gate.outgoing(request({"role": "tool", "content": "API_KEY=sk-live-should-not-matter0123456789"}), "step", chat.id)
        report.check("a request made meanwhile appears without a press", window.until(f"{ROWS} === 7", timeout=12))

        window.ev(ESCAPE)
        report.check("Escape goes back", window.until("!document.querySelector('.sent')"))

        # from the settings: the access section has a group with the way in
        window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: ',', ctrlKey: true, bubbles: true }))")
        window.until("!!document.querySelector('[data-s=access]')")
        window.ev("document.querySelector('[data-s=access]').click()")
        window.until("document.body.innerText.includes('What the model saw')")
        report.check("the settings' access section has it too, with what it is", "secret file" in window.ev("document.body.innerText"))
        window.click_text("button", "What went to the model…")
        report.check("its button opens the panel", window.until("!!document.querySelector('.sent')"))
        window.ev(ESCAPE)
        window.until("!document.querySelector('.sent')")
        problems = window.problems()
        report.check("no content-policy or script errors", problems == [], str(problems))

        # the owner's look: size 15 zooms the page; Ukrainian, dark, teal
        look = {"appearance": {"language": "uk", "theme": "dark", "accent": "teal", "size": 15}}
        (out / "sent" / "settings.json").write_text(json.dumps(look))
        window.open(core, chat.id)
        open_from_palette(window, "Що пішло до моделі…")
        window.until(f"{ROWS} === 5")  # the request made meanwhile hid a key too
        text = window.ev(PAGE)
        report.check("in the interface's language", "Що бачила модель" in text and "приховано: токен" in text and "приховано: пароль" in text, text[:200])
        report.check("a refusal is said in words", "просила прочитати ~/shop/.env" in text, text)
        settle(0.4)
        fits = window.ev(
            "(() => { const h = document.querySelector('.sent header'); const l = document.querySelector('.sent .list');"
            " return h.scrollWidth <= h.clientWidth + 1 && l.scrollWidth <= l.clientWidth + 1; })()"
        )
        report.check("at size 15 the header and the list fit the window", fits)
        window.snap(out / "shots" / "sent-uk-dark-15.png")
        problems = window.problems()
        report.check("no errors there either", problems == [], str(problems))
    finally:
        window.close()
        if core is not None:
            core.stop()
        tomodel.configure(tomodel.Gate(None))
        settle(0.2)
    return report.finish()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        root = Path(sys.argv[1])
        root.mkdir(parents=True, exist_ok=True)
        sys.exit(main(root))
    with tempfile.TemporaryDirectory(prefix="meitapo-ui-sent-", dir="/var/tmp") as tmp:
        sys.exit(main(Path(tmp)))
