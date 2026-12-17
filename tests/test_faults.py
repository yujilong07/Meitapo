"""What a previewed server answers wrongly (app/faults.py, decision 105): read from the start page and from the
server's own output. The servers here are real, on 127.0.0.1."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from meitapo.app import faults
from meitapo.app.faults import Fault


@pytest.mark.parametrize(
    ("path", "status", "wrong"),
    [
        ("/", 500, True), ("/api/x", 503, True), ("/", 422, True), ("/ui/", 404, True), ("/x", 405, True),
        ("/", 200, False), ("/", 307, False), ("/admin", 401, False), ("/admin", 403, False),
        ("/", 404, False),  # a service with nothing at its root
        ("/favicon.ico", 404, False), ("/static/app.js.map", 404, False), ("/.well-known/x", 404, False),
    ],
)  # fmt: skip
def test_what_counts_as_broken(path: str, status: int, wrong: bool):
    assert faults.wrong(path, status) is wrong


# The access logs of uvicorn, werkzeug, http.server and the static site, with what is not one.
OUTPUT = """INFO:     Uvicorn running on http://127.0.0.1:5000 (Press CTRL+C to quit)
INFO:     127.0.0.1:48154 - "GET / HTTP/1.1" 422 Unprocessable Content
127.0.0.1 - - [16/Dec/2026 10:00:00] "\x1b[35mPOST /save?token=1 HTTP/1.1\x1b[0m" 500 -
127.0.0.1 - - [16/Dec/2026 10:00:01] "GET /favicon.ico HTTP/1.1" 404 -
GET /style.css 404
Error 500: something said in words
"""


def test_the_errors_are_read_from_the_servers_own_output():
    assert faults.from_output(OUTPUT) == [
        Fault(method="GET", path="/", status=422),
        Fault(method="POST", path="/save", status=500),
        Fault(method="GET", path="/style.css", status=404),
    ]


def test_a_request_answered_well_since_is_no_longer_an_error():
    later = OUTPUT + 'INFO: 127.0.0.1 - "GET / HTTP/1.1" 200 OK\nGET /style.css 200\n'
    assert [f.path for f in faults.from_output(later)] == ["/save"]
    seen = Fault(method="GET", path="/", status=422, answer="missing")
    assert [f.path for f in faults.from_output(later, seen)] == ["/save"]  # nor what the app saw before
    again = later + 'INFO: 127.0.0.1 - "GET / HTTP/1.1" 500 x\n'
    assert [(f.path, f.status) for f in faults.from_output(again)] == [("/save", 500), ("/", 500)]


def test_what_the_app_saw_comes_first_with_the_answer_and_once():
    seen = Fault(method="GET", path="/", status=422, answer="missing request")
    assert faults.from_output(OUTPUT, seen)[0] == seen and [f.path for f in faults.from_output(OUTPUT, seen)].count("/") == 1
    assert faults.from_output("a server that logs nothing", seen) == [seen]
    many = "".join(f"GET /p{i} 500\n" for i in range(20))
    assert len(faults.from_output(many)) == faults.MAX_FAULTS and len(faults.from_output(many, seen)) == faults.MAX_FAULTS


@pytest.fixture
def server() -> Iterator[Callable[[dict[str, tuple[int, dict[str, str], bytes]]], str]]:
    servers: list[ThreadingHTTPServer] = []

    def serve(pages: dict[str, tuple[int, dict[str, str], bytes]]) -> str:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, headers, body = pages.get(self.path, (404, {}, b"nothing"))
                headers = {name: value.replace("{base}", base) for name, value in headers.items()}
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args: object) -> None:
                return

        made = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        servers.append(made)
        base = f"http://127.0.0.1:{made.server_address[1]}"
        threading.Thread(target=made.serve_forever, daemon=True).start()
        return base + "/"

    yield serve
    for made in servers:
        made.shutdown()
        made.server_close()


def test_the_start_page_is_asked_for_and_its_redirects_followed(server):
    html = {"Content-Type": "text/html"}
    url = server({
        "/": (307, {"Location": "/ui"}, b""),
        "/ui": (301, {"Location": "{base}/ui/"}, b""),  # as a server names itself
        "/ui/": (500, html, b"<html><style>p{}</style><body><h1>Internal</h1>\n <p>Server Error</p></body></html>"),
    })  # fmt: skip
    assert faults.probe(url) == Fault(method="GET", path="/ui/", status=500, answer="Internal Server Error")


@pytest.mark.parametrize(
    "pages",
    [
        {"/": (200, {}, b"fine")},
        {"/": (404, {}, b"an API has nothing at its root")},
        {"/": (302, {"Location": "/login"}, b""), "/login": (401, {}, b"")},
        {"/": (302, {"Location": "http://example.com/"}, b"")},  # elsewhere: not asked
        {"/": (302, {"Location": "/"}, b"")},  # round in a circle
    ],
)
def test_a_start_page_with_nothing_wrong(server, pages):
    assert faults.probe(server(pages)) is None


def test_a_server_that_is_gone_is_no_fault():
    assert faults.probe("http://127.0.0.1:1/") is None


def test_the_output_the_model_is_told_names_the_projects_files_and_nothing_else_of_this_computer(tmp_path: Path):
    root = tmp_path / "shop"
    said = (
        f'  File "{root}/app/main.py", line 3\n'
        f'  File "{Path.home()}/.local/lib/python3.14/site-packages/starlette/routing.py", line 1\n'
        '  File "/usr/lib/python3.14/asyncio/runners.py", line 2\n'
        '\x1b[31mGET /ui/dashboard HTTP/1.1\x1b[0m\n'
    )
    told = faults.tidy(said, root)
    assert 'File "app/main.py"' in told and 'File ".../routing.py"' in told and 'File ".../runners.py"' in told
    assert str(Path.home()) not in told and str(tmp_path) not in told and "\x1b" not in told
    assert "GET /ui/dashboard HTTP/1.1" in told  # an address of the site is not a path of the computer
    long = faults.tidy("\n".join(f"line {n}" for n in range(500)), root)
    assert long.endswith("line 499") and len(long.splitlines()) == faults.LOG_LINES
    assert len(faults.tidy("x" * 10_000, root)) == faults.LOG_LENGTH


def test_a_request_that_names_another_computer_is_not_read_from_the_output():
    """The output is written by the project's code: the app asks again for what it reads there."""
    printed = (
        '"GET @attacker.example/x HTTP/1.1" 500\n"GET http://example.com/ HTTP/1.1" 502\n'
        'x - - "GET example.com:443 HTTP/1.1" 500\n"GET /ours HTTP/1.1" 500\n'
    )
    assert [f.path for f in faults.from_output(printed)] == ["/ours"]


def test_nothing_but_a_path_of_the_preview_is_asked_for(monkeypatch):
    monkeypatch.setattr(faults.httpx, "Client", None)  # no request can be made at all
    assert faults.probe("http://127.0.0.1:5000/", "@attacker.example/x") is None
    assert faults.probe("http://127.0.0.1:5000/", "http://attacker.example/") is None


def test_a_path_no_address_can_hold_is_no_fault_and_no_crash():
    assert faults.probe("http://127.0.0.1:1/", "/\x01") is None


def test_only_where_a_path_begins_is_a_place_of_the_computer_hidden(tmp_path: Path):
    log = "GET /static/tmp/app.js 404\nhttp://localhost:5000/var/x/y\nopen /var/lib/app/db failed"
    assert faults.tidy(log, tmp_path) == "GET /static/tmp/app.js 404\nhttp://localhost:5000/var/x/y\nopen .../db failed"
