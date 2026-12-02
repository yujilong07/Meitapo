"""Stands in for llama-server in tests and UI demos, without a model.

GET /health answers 503 while "loading", then 200.
POST /v1/chat/completions streams a canned markdown answer the way
llama-server does (SSE chunks, reasoning when thinking is on, timings).
With tools in the request it acts like an agent: to a user message it
answers with an edit_file call on <first shared folder>/notes.txt
(milk -> bread); to a tool result it answers with a short confirmation.

Flags: --host, --port, --load-seconds N, --crash, --token-delay SECONDS.
Everything else (model path, context size...) is accepted and ignored.
"""

from __future__ import annotations

import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ANSWER = """Ось короткий приклад функції, яка рахує слова:

```python
def count_words(text: str) -> int:
    \"\"\"Повертає кількість слів у тексті.\"\"\"
    return len(text.split())
```

Як це працює:

1. `split()` ділить рядок за пробілами;
2. `len()` рахує отримані частини.

> Порада: для тексту з розділовими знаками краще використати `re.findall(r"\\w+", text)`.
"""
REASONING = "Користувач хоче функцію підрахунку слів. Найпростіше — split() і len(). Додам приклад і пораду."


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2], strict=False))
    if "--crash" in argv:
        print("error: failed to load model (fake)", flush=True)
        return 3
    loaded_at = time.monotonic() + float(args.get("--load-seconds", 0))
    delay = float(args.get("--token-delay", 0.03))

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self) -> None:  # noqa: N802
            ready = time.monotonic() >= loaded_at
            body = b'{"status":"ok"}' if ready else b'{"status":"loading"}'
            self.send_response(200 if ready else 503)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            request = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            thinking = (request.get("chat_template_kwargs") or {}).get("enable_thinking", False)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "close")
            self.end_headers()

            def chunk(delta: dict, **extra: object) -> None:
                payload = {"choices": [{"index": 0, "delta": delta}], **extra}
                self.wfile.write(f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()

            if thinking:
                for word in REASONING.split(" "):
                    chunk({"reasoning_content": word + " "})
                    time.sleep(delay)
            messages = request.get("messages", [])
            answer = ANSWER
            if request.get("tools") and messages and messages[-1]["role"] == "user":
                system = messages[0].get("content", "") if messages[0]["role"] == "system" else ""
                folder = (re.search(r"^- ([^/]+)/", system, re.M) or [None, "folder"])[1]
                arguments = json.dumps({"path": f"{folder}/notes.txt", "old_text": "milk", "new_text": "bread"})
                chunk({"content": "Зараз заміню."})
                chunk({"tool_calls": [{"index": 0, "id": "call_demo", "function": {"name": "edit_file", "arguments": arguments}}]})
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return
            if request.get("tools") and messages and messages[-1]["role"] == "tool":
                answer = "Готово: у `notes.txt` замінив **milk** на **bread**."
            pieces = [answer[i : i + 6] for i in range(0, len(answer), 6)]
            for piece in pieces:
                chunk({"content": piece})
                time.sleep(delay)
            prompt = sum(len(m.get("content", "")) for m in request.get("messages", [])) // 4
            timings = {
                "prompt_n": 12,
                "cache_n": max(0, prompt - 12),
                "prompt_per_second": 48.0,
                "predicted_n": len(pieces),
                "predicted_per_second": 1 / delay if delay else 99.0,
            }
            chunk({}, timings=timings)
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def log_message(self, *_args: object) -> None:
            pass

    server = ThreadingHTTPServer((args.get("--host", "127.0.0.1"), int(args["--port"])), Handler)
    print("listening", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
