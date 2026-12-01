"""Stands in for llama-server in tests: /health answers 503 while "loading", then 200.

Flags it understands: --host, --port, --load-seconds N, --crash.
Everything else (model path, context size...) is accepted and ignored.
"""

from __future__ import annotations

import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer


def main(argv: list[str]) -> int:
    args = dict(zip(argv[::2], argv[1::2], strict=False))
    if "--crash" in argv:
        print("error: failed to load model (fake)", flush=True)
        return 3
    loaded_at = time.monotonic() + float(args.get("--load-seconds", 0))

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            ready = time.monotonic() >= loaded_at
            self.send_response(200 if ready else 503)
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}' if ready else b'{"status":"loading"}')

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer((args.get("--host", "127.0.0.1"), int(args["--port"])), Handler)
    print("listening", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
