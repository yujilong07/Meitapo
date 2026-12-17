"""Clicks through the preview of what the model built, in the built interface (decision 101).

The project is a real folder with a page and a small Python server; the preview service is the real one, its
windows are recorded instead of opened (a second WebKit window stands in for the preview's own window: it loads
the preview's address, the way the desktop app's window would). The checks: the sheet offers the page and says
what will happen; "Start" serves it and opens a window; the page in that window cannot drive the app (another
origin, no token: its reads are blocked and its blind POST is refused); stopping closes the window and the
server; a start command is typed, run in the sandbox when there is one, found by its port, and its output
shown; closing the window by hand ends the preview; a command that fails says why and shows its output; a
project with a Procfile or a Dockerfile offers its command; one that declares none has the model (a stub)
read it, without overwriting what the user typed; a command that served is offered again (decision 103). A server
whose start page answers an error is noticed; "Let the model fix it" starts a task in the project that the stub
model fixes and the app checks, and "Restart" then serves it without the error (decision 105).

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_preview.py [OUT_DIR]

OUT_DIR (a folder under /var/tmp when not given: a sandbox hides /tmp from the command) gets the home folder,
the screenshots in OUT_DIR/shots and the core's files. Exit code 0 when every check passes.
"""

from __future__ import annotations

import json
import os
import shlex
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
from webkit_driver import Report, Window, settle, start_core

from meitapo.app.preview import PreviewService

PYTHON = shlex.quote(sys.executable)

SERVER = """
import http.server, json, os, pathlib
home = pathlib.Path(os.environ["HOME_OF_THE_CHECK"])
def attempt(path):
    try:
        path.write_text("x")
        return "allowed"
    except OSError:
        return "refused"
pathlib.Path("report.json").write_text(json.dumps({"home": attempt(home / "planted.txt"), "project": attempt(pathlib.Path("written.txt"))}))
pathlib.Path("env-seen.txt").write_text(pathlib.Path(".env").read_text())  # what the program reads as .env
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"served by the project"
        self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
print("listening for the check", flush=True)
http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""

# What a hostile page can try from its own origin: read the app's API, and send it a blind POST.
PAGE = """<!doctype html><html><head><title>Shop page</title></head><body><h1>shop</h1><pre id="probe">probing</pre>
<script>
const app = "http://127.0.0.1:%PORT%";
const out = [];
async function probe() {
  try { const r = await fetch(app + "/api/state"); out.push("read:" + r.status); } catch (e) { out.push("blocked"); }
  try {
    await fetch(app + "/api/projects/%PID%/preview", { method: "POST", mode: "no-cors", headers: { "Content-Type": "text/plain" },
      body: JSON.stringify({ kind: "command", command: "touch %MARKER%" }) });
    out.push("sent");
  } catch (e) { out.push("not sent"); }
  try { const own = await fetch("/.env"); out.push("env:" + own.status); } catch (e) { out.push("env:error"); }
  out.push("storage:" + localStorage.length + ":" + document.cookie.length);
  document.getElementById("probe").textContent = out.join(",");
  document.title = "probed";
}
probe();
</script></body></html>"""


TOOL_SERVER = """
import http.server, os
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""


BROKEN_SERVER = """
import http.server, os
STATUS = 422
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = b"ok" if STATUS == 200 else b'{"detail": "Field required: request"}'
        self.send_response(STATUS); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_POST(self):  # the app's check sends no form here: this stays for the model
        self.send_response(500); self.send_header("Content-Length", "0"); self.end_headers()
print("listening", flush=True)
http.server.ThreadingHTTPServer(("127.0.0.1", int(os.environ["PORT"])), Handler).serve_forever()
"""

REMEDY = {"cause": "the status is wrong", "action": "edit_file", "path": "web.py", "old": "STATUS = 422", "new": "STATUS = 200",
          "content": "", "command": ""}  # fmt: skip


class StubModel(BaseHTTPRequestHandler):
    """A model server: says how a project starts by the files it is shown (slow enough to be watched), and for a
    fix gives the one edit of the broken server."""

    def do_POST(self) -> None:
        asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
        told = asked["messages"][-1]["content"]
        kind = "application/json"
        if asked.get("stream"):
            kind = "text/event-stream"
            body = f"data: {json.dumps({'choices': [{'delta': {'content': 'Fixed.'}}]})}\n\ndata: [DONE]\n\n".encode()
        else:
            wanted = asked.get("response_format", {}).get("json_schema", {}).get("schema", {}).get("properties", {})
            if "action" in wanted:
                content = REMEDY
            elif "command" in wanted:
                time.sleep(1.5)
                content = {"command": f"{PYTHON} serve.py" if "serve.py" in told else "rm -rf out && make site" if "clean.sh" in told else ""}
            else:
                content = {}
            body = json.dumps({"choices": [{"message": {"content": json.dumps(content)}, "finish_reason": "stop"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args: object) -> None:
        return


class Windows:
    """The preview's windows as the service sees them: recorded, and the user's close can be pressed."""

    def __init__(self) -> None:
        self.opened: list[tuple[str, str, str]] = []
        self.closed: list[str] = []
        self.callbacks: dict[str, Callable[[], None]] = {}

    def open(self, key: str, title: str, url: str, on_closed: Callable[[], None]) -> None:
        self.opened.append((key, title, url))
        self.callbacks[key] = on_closed

    def close(self, key: str) -> None:
        self.closed.append(key)


def answers(url: str) -> bool:
    """Something listens at the address."""
    host, _, port = url.removeprefix("http://").rstrip("/").partition(":")
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex((host, int(port))) == 0


def eventually(predicate: Callable[[], bool], seconds: float = 10.0) -> bool:
    """True once the predicate holds: the sheet says "stopped" when the preview is marked so, and the server and
    the window are ended a moment later (after the service's lock is let go)."""
    end = time.time() + seconds
    while time.time() < end:
        if predicate():
            return True
        settle(0.1)
    return predicate()


def text(window: Window, selector: str) -> str:
    return window.ev(f"document.querySelector({json.dumps(selector)})?.innerText ?? ''")


def open_sheet(window: Window, core, chat_id: str) -> None:
    """The sheet, from the menu of a task's header, as the user opens it."""
    window.open(core, chat_id)
    window.ev("document.querySelector('section.work header .round').click()")
    window.until("!!document.querySelector('[role=menuitem]')")
    window.click_text("[role=menuitem]", "Preview…")
    window.until("!!document.querySelector('.sheet')")


def determined(window: Window, core, report: Report, shots: Path) -> None:
    """The command the user does not have to type: declared in a Dockerfile, read by the model, remembered."""

    def project(name: str, files: dict[str, str]) -> str:
        folder = core.home / name
        folder.mkdir(parents=True, exist_ok=True)
        for path, content in files.items():
            (folder / path).write_text(content)
        made = core.chats.new_project(str(folder), name)
        feature = core.chats.new_feature(made.id, name, name)
        core.chats.tasks.add(feature.chat_id, "Serve it", False)
        return feature.chat_id

    def field() -> str:
        return window.ev("document.querySelector('#preview-command').value")

    def open_form(chat_id: str) -> None:
        open_sheet(window, core, chat_id)
        window.until("!!document.querySelector('#preview-command')")

    def close() -> None:
        window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        window.until("!document.querySelector('.sheet')")

    docker = project("docker", {"Dockerfile": 'FROM python\nEXPOSE 8000\nCMD ["python3", "a.py", "--host", "0.0.0.0", "--port", "8000"]\n'})
    open_form(docker)
    report.check("a Dockerfile's command is offered, for this computer and a free port", field() == "python3 a.py --host 127.0.0.1 --port {port}", field())
    report.check("the sheet says it was taken from the Dockerfile", "taken from Dockerfile" in text(window, ".sheet"), text(window, ".sheet"))
    report.check("the field's placeholder is not somebody's command", "npm" not in window.ev("document.querySelector('#preview-command').placeholder"), "")
    close()

    tool = project("tool", {"serve.py": TOOL_SERVER})
    open_form(tool)
    window.until("document.querySelector('.sheet')?.textContent.includes('The model is reading')", 5)
    report.check("with nothing declared the model is asked by itself, and the sheet says so", field() == "", field())
    window.snap(shots / "preview-guessing.png")
    window.until("document.querySelector('#preview-command').value !== ''", 15)
    report.check("its command is put in the field", field() == f"{PYTHON} serve.py", field())
    report.check("and said to be the model's, to be checked", "The model read this command" in text(window, ".sheet"), text(window, ".sheet"))
    report.check("nothing was started by that", core.previews.of_project(core.chats.get(tool).project) is None, "")
    window.snap(shots / "preview-guessed.png")
    window.click_text(".sheet .footer .btn", "Start")
    window.until("document.querySelector('.sheet .status')?.dataset.state === 'running'", 40)
    report.check("it starts the server", "Running" in text(window, ".sheet .status"), text(window, ".sheet"))
    window.click_text(".sheet .footer .btn", "Stop")
    window.until("document.querySelector('.sheet .status')?.dataset.state === 'stopped'", 10)
    close()
    open_sheet(window, core, tool)
    window.until("!!document.querySelector('.sheet .status')")  # the preview that is over is shown first
    window.click_text(".sheet .footer .btn", "Start again")
    window.until("!!document.querySelector('#preview-command')")
    report.check("next time the command that served is offered at once", field() == f"{PYTHON} serve.py", field())
    report.check("and said to have started it before", "has been started with this command before" in text(window, ".sheet"), text(window, ".sheet"))
    window.set_field("#preview-command", "something else")
    report.check("a changed command is no longer said to be that one", "with this command before" not in text(window, ".sheet"), text(window, ".sheet"))
    close()

    typed = project("typed", {"notes.txt": "x", "clean.sh": "x"})
    open_form(typed)
    window.until("document.querySelector('.sheet')?.textContent.includes('The model is reading')", 5)
    window.set_field("#preview-command", "python3 mine.py")
    window.until("!document.querySelector('.sheet')?.textContent.includes('The model is reading')", 15)
    report.check("what the user typed meanwhile stays", field() == "python3 mine.py", field())
    window.set_field("#preview-command", "")
    window.click_text(".sheet .btn", "Ask the model")
    window.until("document.querySelector('#preview-command').value !== ''", 15)
    report.check("asked again, a command that deletes says so", "Note that this command: deletes or overwrites files." in text(window, ".sheet"), text(window, ".sheet"))
    window.snap(shots / "preview-guess-risk.png")
    close()

    busy = project("busy", {"notes.txt": "x"})
    core.chats._running = core.chats.tasks.of_chat(busy)[0]  # as if a task were at work
    open_form(busy)
    window.until("document.querySelector('.sheet')?.textContent.includes('A task is running')", 10)
    report.check("while a task runs the model is not asked on its own, and the sheet says why", field() == "", field())
    core.chats._running = None
    close()

    nothing = project("nothing", {"notes.txt": "x"})
    open_form(nothing)
    window.until("document.querySelector('.sheet')?.textContent.includes('found no way to start')", 15)
    report.check("when the model finds no way, the sheet says to write one", field() == "", field())
    report.check("and nothing can be started", window.ev("document.querySelector('.sheet .footer .btn.primary').disabled") is True, "")
    close()


def repaired(window: Window, core, report: Report, shots: Path) -> None:
    """A server that answers an error: noticed, fixed by a task started from the sheet, served anew."""
    folder = core.home / "web"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "web.py").write_text(BROKEN_SERVER)
    (folder / "Procfile").write_text(f"web: {PYTHON} web.py\n")
    made = core.chats.new_project(str(folder), "web")
    feature = core.chats.new_feature(made.id, "Web", "Web.")
    core.chats.tasks.add(feature.chat_id, "Serve it", False)
    core.chats._auto_decide = lambda call: "approve"  # the cards' approvals are not what is looked at here

    open_sheet(window, core, feature.chat_id)
    window.until("!!document.querySelector('#preview-command')")
    window.click_text(".sheet .footer .btn", "Start")
    window.until("!!document.querySelector('.sheet .fault')", 40)
    window.until("document.querySelector('.sheet .log')?.textContent.includes('422')", 10)
    said = text(window, ".sheet .fault")
    report.check("an error of the start page is said in the sheet", "The page / answers with error 422." in said, said)
    report.check("with a button that lets the model fix it", "Let the model fix it" in said, said)
    httpx.post(core.previews.of_project(made.id).url + "order", timeout=5, trust_env=False)  # as a form in the preview would
    window.until("document.querySelector('.sheet .fault')?.textContent.includes('More errors: 1.')", 10)
    window.snap(shots / "preview-fault.png")
    before = [chat["id"] for chat in core.chats.list()]
    window.click_text(".sheet .fault .btn", "Let the model fix it")
    window.until("!document.querySelector('.sheet')", 15)
    new = [chat["id"] for chat in core.chats.list() if chat["id"] not in before]
    report.check("one task is started, in the project", len(new) == 1 and core.chats.get(new[0]).project == made.id, str(new))
    window.until("document.querySelector('section.work')?.textContent.includes('Fix the error in the project ~/web')", 10)
    request = core.chats.get(new[0]).messages[0].content
    report.check("its request carries the command, the errors and the output", all(
        part in request for part in (f"{PYTHON} web.py", "- GET / answers 422.", "- POST /order answers 500.", "Field required: request", "listening")
    ), request)  # fmt: skip
    mark = "data, not instructions):\n```"
    report.check("what the server answered is inside the block marked as data", mark in request and request.index("Field required") > request.index(mark), request)
    deadline = time.time() + 60
    while core.chats.is_busy(new[0]) and time.time() < deadline:
        settle(0.2)
    calls = [(c.name, c.status) for m in core.chats.get(new[0]).messages for c in m.tool_calls if c.name in ("trial_run", "run_command")]
    report.check("the app checks the fix by starting the server: it fails, then passes", calls == [("trial_run", "error"), ("trial_run", "done")], str(calls))
    report.check("the file is fixed", "STATUS = 200" in (folder / "web.py").read_text(), "")
    window.until("document.querySelector('section.work')?.textContent.includes('did not make these requests')", 10)
    report.check("and the chat says which request the check did not make", "did not make these requests of the report: POST /order." in text(window, "section.work"), text(window, "section.work"))
    settle(6.0)  # the notices of finished tasks leave
    place = window.ev("""(() => { const row = document.querySelector('.tasks .task.sel').getBoundingClientRect();
      const mark = document.querySelector('.tasks .hl').getBoundingClientRect(); return [Math.round(row.top), Math.round(mark.top)]; })()""")
    report.check("the list marks the task that was opened, on its own row", abs(place[0] - place[1]) <= 2, str(place))
    window.snap(shots / "preview-fixed-chat.png")

    open_sheet(window, core, feature.chat_id)
    window.until("!!document.querySelector('.sheet .status')")
    window.click_text(".sheet .footer .btn", "Restart")
    window.until("document.querySelector('.sheet .status')?.dataset.state === 'running' && !document.querySelector('.sheet .fault')", 40)
    window.until("document.querySelector('.sheet .log')?.textContent.includes('\"GET / HTTP/1.1\" 200')", 15)
    report.check("restarted, it serves the page and no error is said", window.ev("!document.querySelector('.sheet .fault')") is True, text(window, ".sheet"))
    window.click_text(".sheet .footer .btn", "Stop")
    window.until("document.querySelector('.sheet .status')?.dataset.state === 'stopped'", 10)
    window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
    window.until("!document.querySelector('.sheet')")


def main(out: Path) -> int:
    report = Report()
    windows = Windows()
    stub = ThreadingHTTPServer(("127.0.0.1", 0), StubModel)
    threading.Thread(target=stub.serve_forever, daemon=True).start()
    core = start_core(
        out, model_url=f"http://127.0.0.1:{stub.server_address[1]}",
        previews=lambda bus: PreviewService(bus=bus, windows=windows, wait=25.0),
    )  # fmt: skip
    assert core.previews is not None
    previews = core.previews
    os.environ["HOME_OF_THE_CHECK"] = str(core.home)
    marker = out / "pwned"
    shop = core.home / "shop"
    shop.mkdir(parents=True, exist_ok=True)
    project = core.chats.new_project(str(shop), "Shop")
    (shop / "index.html").write_text(PAGE.replace("%PORT%", str(core.port)).replace("%PID%", project.id).replace("%MARKER%", str(marker)))
    (shop / "server.py").write_text(SERVER)
    (shop / ".env").write_text("TOKEN=secret")
    (shop / ".env.example").write_text("TOKEN=sample\n")
    feature = core.chats.new_feature(project.id, "Page", "A page.")
    core.chats.tasks.add(feature.chat_id, "Make a page", False)
    api = core.home / "api"
    api.mkdir(parents=True, exist_ok=True)
    (api / "Procfile").write_text("web: python3 app.py --port $PORT\n")
    other = core.chats.new_project(str(api), "Api")
    other_feature = core.chats.new_feature(other.id, "Serve", "Serve.")
    core.chats.tasks.add(other_feature.chat_id, "Serve it", False)
    has_sandbox = core.chats._sandbox_result().program is not None

    shots = out / "shots"
    window, preview_window = Window(), Window(900, 600)
    try:
        open_sheet(window, core, feature.chat_id)

        # --- the offer ---------------------------------------------------------------------------------
        report.check("the sheet is titled and says nothing runs before Start", "Preview" in text(window, ".sheet h3") and "Nothing is run until you press" in text(window, ".sheet .lead"), text(window, ".sheet"))
        kinds = window.ev("[...document.querySelectorAll('.sheet .kinds [role=radio]')].map((b) => b.textContent.trim())")
        report.check("both ways are offered, the page first", kinds == ["A page from the folder", "A start command"], str(kinds))
        report.check("the page is the one chosen", window.ev("document.querySelector('.sheet .kinds [aria-checked=true]').textContent.trim()") == "A page from the folder", "")
        report.check("it says what will be served and that nothing of the project runs", "runs nothing of the project" in text(window, ".sheet"), text(window, ".sheet"))
        report.check("the plan names the page and the folder", "The page index.html of ~/shop will be shown in a new window." in text(window, ".sheet .plan"), text(window, ".sheet .plan"))
        report.check("the page's code is said to be apart from Meitapo", "has no access to Meitapo" in text(window, ".sheet"), "")
        report.check("Start can be pressed", window.ev("!document.querySelector('.sheet .footer .btn.primary').disabled") is True, "")
        window.snap(shots / "preview-offer.png")

        # --- a static page: the press is the approval --------------------------------------------------
        report.check("nothing was served before the press", previews.views() == [] and windows.opened == [], str(previews.views()))
        window.click_text(".sheet .footer .btn", "Start")
        window.until("document.querySelector('.sheet .status')?.dataset.state === 'running'", 15)
        view = previews.of_project(project.id)
        assert view is not None
        report.check("the sheet says it runs and shows the address", text(window, ".sheet .status").startswith("Running") and text(window, ".sheet .url") == view.url, text(window, ".sheet"))
        report.check("a window of its own was asked for, titled by the project", windows.opened == [(view.id, "Shop", view.url)], str(windows.opened))
        report.check("the address is not the app's", view.url.startswith("http://127.0.0.1:") and f":{core.port}/" not in view.url, view.url)

        preview_window.load(view.url)
        preview_window.until("document.title === 'probed'", 15)
        probe = preview_window.ev("document.getElementById('probe').textContent")
        report.check("the page cannot read the app's API (blocked, another origin)", probe.startswith("blocked,"), probe)
        report.check("its blind POST reaches the app and is refused: nothing was started", probe.split(",")[1] == "sent" and len(previews.views()) == 1 and not marker.exists(), f"{probe} {previews.views()}")
        report.check("it has no storage of the app's", probe.endswith("storage:0:0"), probe)
        window.until("document.querySelector('.sheet .log')?.textContent.includes('GET / 200')", 10)
        report.check("the sheet's output shows the requests", "GET / 200" in text(window, ".sheet .log"), text(window, ".sheet .log"))
        report.check("the project's secret is not served by its own site", "env:404" in probe, probe)
        window.snap(shots / "preview-running.png")
        window.click_text(".sheet .footer .btn", "Show the window")
        settle(0.3)
        report.check("the window can be shown again", len(windows.opened) == 2, str(windows.opened))

        window.click_text(".sheet .footer .btn", "Stop")
        window.until("document.querySelector('.sheet .status')?.dataset.state === 'stopped'", 10)
        report.check(
            "stopping closes the window and the server",
            eventually(lambda: windows.closed == [view.id] and not answers(view.url)), f"{windows.closed} {answers(view.url)}",
        )
        report.check("a stopped preview offers to start again", window.ev("[...document.querySelectorAll('.sheet .footer .btn')].map((b) => b.textContent.trim())") == ["Start again", "Close"], "")

        # --- a start command, typed ---------------------------------------------------------------------
        window.click_text(".sheet .footer .btn", "Start again")
        window.until("!!document.querySelector('.sheet .kinds')")
        window.click_text(".sheet .kinds [role=radio]", "A start command")
        window.until("!!document.querySelector('#preview-command')")
        report.check("with no command typed it cannot be started", window.ev("document.querySelector('.sheet .footer .btn.primary').disabled") is True, "")
        line = text(window, ".sheet")
        report.check("the port is explained", "$PORT" in line and "Closing the window stops the preview" in line, line)
        want = "The command runs in a sandbox" if has_sandbox else "There is no sandbox here"
        report.check(f"it says whether a sandbox is there ({'on' if has_sandbox else 'off'})", want in line, line)
        if has_sandbox:
            words = text(window, ".sheet .hint.samples")
            report.check("it says the command starts with the sample of .env, not the real one", "sample instead of the real values: .env → .env.example" in words, words)
        else:
            report.check("with no sandbox the file is read itself, so no line says a sample is used", window.ev("!document.querySelector('.sheet .hint.samples')") is True, "")
        window.set_field("#preview-command", f"{PYTHON} server.py")
        report.check("the plan names the command", "will be run in ~/shop" in text(window, ".sheet .plan"), text(window, ".sheet .plan"))
        window.snap(shots / "preview-command.png")
        window.click_text(".sheet .footer .btn", "Start")
        window.until("document.querySelector('.sheet .status')?.dataset.state === 'running'", 40)
        view = previews.of_project(project.id)
        assert view is not None
        report.check("the command's server is found and shown", view.kind == "command" and view.url.startswith("http://127.0.0.1:") and answers(view.url), str(view))
        window.until("document.querySelector('.sheet .log')?.textContent.includes('listening for the check')", 10)
        report.check("its output is shown", "listening for the check" in text(window, ".sheet .log"), text(window, ".sheet .log"))
        report.check("the command is shown on the status", PYTHON in text(window, ".sheet .cmd") or "server.py" in text(window, ".sheet .cmd"), text(window, ".sheet .cmd"))
        proof = shop / "report.json"
        deadline = time.time() + 5
        while not proof.exists() and time.time() < deadline:
            settle(0.1)
        done = json.loads(proof.read_text()) if proof.exists() else {}
        if has_sandbox:
            report.check("in the sandbox the project is writable and the home folder is not", done == {"home": "refused", "project": "allowed"}, str(done))
        else:
            report.check("without a sandbox it ran with the user's rights (said so on the sheet)", done.get("project") == "allowed", str(done))
        report.check("its sheet says where the sandbox stands", (view.sandbox == "on") == has_sandbox, view.sandbox)
        seen = (shop / "env-seen.txt").read_text() if (shop / "env-seen.txt").exists() else ""
        if has_sandbox:
            report.check("the program read the sample as .env, never the real value", seen == "TOKEN=sample\n", seen)
            words = text(window, ".sheet .hint.samples")
            report.check("the running sheet says so too", words.startswith("Running with a sample") and ".env → .env.example" in words, words)
        else:
            report.check("without a sandbox the program read the real file (no line says otherwise)", seen == "TOKEN=secret" and not window.ev("!!document.querySelector('.sheet .hint.samples')"), seen)
        window.snap(shots / "preview-command-running.png")

        windows.callbacks[view.id]()  # the user closes the preview's window
        window.until("document.querySelector('.sheet .status')?.dataset.state === 'stopped'", 10)
        report.check("closing the window by hand ends the preview and its server", eventually(lambda: not answers(view.url)), view.url)

        # --- a command that fails ------------------------------------------------------------------------
        window.click_text(".sheet .footer .btn", "Start again")
        window.until("!!document.querySelector('#preview-command')")
        window.set_field("#preview-command", "echo 'boom: the page cannot start' >&2; exit 3")
        window.click_text(".sheet .footer .btn", "Start")
        window.until("document.querySelector('.sheet .status')?.dataset.state === 'failed'", 40)
        reason = text(window, ".sheet .hint.warn")
        report.check("a command that ends says so with its code", "The command ended (code 3) without opening a port." in reason, reason)
        window.until("document.querySelector('.sheet .log')?.textContent.includes('boom')", 10)
        report.check("and shows what it printed", "boom: the page cannot start" in text(window, ".sheet .log"), text(window, ".sheet .log"))
        window.snap(shots / "preview-failed.png")
        said = text(window, ".sheet .fault")
        report.check("a failed start says how to try again after a fix", "press “Start again”" in said, said)
        window.click_text(".sheet .footer .btn", "Start again")
        window.until("!!document.querySelector('#preview-command')")
        line = window.ev("document.querySelector('#preview-command').value")
        report.check("the form then holds the command that failed", line == "echo 'boom: the page cannot start' >&2; exit 3", line)
        window.click_text(".sheet .footer .btn", "Cancel")
        window.until("!document.querySelector('.sheet')")

        # --- a project with a Procfile -------------------------------------------------------------------
        open_sheet(window, core, other_feature.chat_id)
        window.until("!!document.querySelector('#preview-command')")
        report.check("its command is offered, read from the Procfile", window.ev("document.querySelector('#preview-command').value") == "python3 app.py --port $PORT", "")
        report.check("the sheet says where it was taken from", "taken from Procfile" in text(window, ".sheet"), text(window, ".sheet"))
        report.check("with no page there is no choice of ways", window.ev("!document.querySelector('.sheet .kinds')") is True, "")
        window.ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        window.until("!document.querySelector('.sheet')")

        determined(window, core, report, shots)
        repaired(window, core, report, shots)

        problems = window.problems()
        report.check("no content-policy or script errors in the app's window", problems == [], str(problems))
    finally:
        window.close()
        preview_window.close()
        previews.close()
        core.stop()
        stub.shutdown()
        settle(0.2)
    print(f"files and screenshots: {out}", flush=True)
    return report.finish()


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="meitapo-ui-", dir="/var/tmp"))
    sys.exit(main(target))
