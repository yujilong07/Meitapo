"""Checks a long answer as it streams into the built interface.

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_stream.py [OUT_DIR]

A model server of its own streams an answer in three parts and waits between them. What is already written
must stay in the page as it is (rendering the whole answer for every few characters froze the window for up
to 170 ms at 24,000 characters), and the finished answer must look exactly as it does when the chat is
opened again. Exit code 0 when every check passes.
"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from webkit_driver import Report, Window, pump_until, settle, start_core

from meitapo.app.chat import Message
from meitapo.app.server import TOKEN_HEADER

# Markdown whose blocks depend on each other: a list, a table, a fenced block holding blank lines, a link
# defined at the end.
FIRST = "## Plan\n\nRead the [guide][g] first.\n\n- one\n- two\n\n"
SECOND = "```python\ndef f():\n    return 1\n\n\ndef g():\n    return 2\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n"
THIRD = "The last paragraph says <img src=x onerror=alert(1)> and ends here.\n\n[g]: https://example.com/guide\n"


class Model(BaseHTTPRequestHandler):
    gates = (threading.Event(), threading.Event())

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        if not body.get("stream"):
            data = b'{"choices":[{"message":{"content":"{}"}}]}'
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for part, gate in ((FIRST, self.gates[0]), (SECOND, self.gates[1]), (THIRD, None)):
            for at in range(0, len(part), 4):
                self._send(part[at : at + 4])
                time.sleep(0.01)
            if gate is not None:
                time.sleep(0.1)
                self._send("")  # the core sends what it holds with the next piece, at most every 50 ms
                gate.wait(30)
        self.wfile.write(b"data: [DONE]\n\n")

    def _send(self, content: str) -> None:
        self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': content}}]})}\n\n".encode())
        self.wfile.flush()

    def do_GET(self) -> None:
        self.send_response(404)
        self.end_headers()

    def log_message(self, *_args: object) -> None:
        pass


ANSWER = "[...document.querySelectorAll('.ai')].at(-1)"


def main(out: Path) -> int:
    report = Report()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    core = start_core(out / "stream", model_url=f"http://127.0.0.1:{server.server_address[1]}")
    window = Window()
    try:
        chat = core.chats.create()
        chat.messages += [Message(role="user", content="hello"), Message(role="assistant", content="Hi.", status="done")]
        chat.title = "A long answer"
        core.chats._touch(chat)
        window.open(core, chat.id)
        origin = f"http://127.0.0.1:{core.port}"
        httpx.post(
            f"{origin}/api/chats/{chat.id}/messages", headers={TOKEN_HEADER: core.token, "Origin": origin},
            json={"text": "tell me the plan"},
        ).raise_for_status()  # fmt: skip
        window.until(f"(({ANSWER})?.textContent || '').includes('two')")
        window.ev(f"(() => {{ window.__heading = ({ANSWER}).querySelector('h2'); return true; }})()")
        Model.gates[0].set()
        window.until(f"(({ANSWER})?.querySelector('table')?.textContent || '').includes('2')")
        report.check("what is written stays in the page while more streams", window.ev("window.__heading.isConnected"))
        report.check(
            "a code block with blank lines is one block while streaming",
            window.ev(f"({ANSWER}).querySelectorAll('.code-block').length") == 1,
        )
        Model.gates[1].set()
        pump_until(lambda: core.chats.get(chat.id).messages[-1].status == "done", 20, "the answer")
        window.until(f"!({ANSWER}).classList.contains('streaming')")
        settle(0.5)
        streamed = window.ev(f"({ANSWER}).innerHTML.replace(/<!--.*?-->/g, '')")
        report.check("model markup is cleaned as it streams", "onerror" not in streamed, streamed[-200:])
        problems = window.problems()
        window.snap(out / "shots" / "stream.png")
        window.open(core, chat.id)
        window.until(f"(({ANSWER})?.textContent || '').includes('ends here')")
        settle(0.5)
        opened = window.ev(f"({ANSWER}).innerHTML.replace(/<!--.*?-->/g, '')")
        report.check("the finished answer is what opening the chat again shows", streamed == opened, f"{streamed!r} != {opened!r}")
        report.check("a link defined at the end is a link", 'href="https://example.com/guide"' in streamed)
        problems += window.problems()
        report.check("no content-policy or script errors", problems == [], str(problems))
    finally:
        for gate in Model.gates:
            gate.set()
        window.close()
        core.stop()
        server.shutdown()
        settle(0.2)
    return report.finish()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(main(Path(sys.argv[1]).resolve()))
    with tempfile.TemporaryDirectory(prefix="meitapo-ui-", dir="/var/tmp") as folder:
        sys.exit(main(Path(folder)))
