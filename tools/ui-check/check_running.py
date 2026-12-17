"""Checks what the "What's running" panel shows in the built interface (decision 118).

Usage (from the repository root, after `npm --prefix frontend run build`):
    .venv/bin/python tools/ui-check/check_running.py [OUT_DIR]

A project's folder gets two real programs that listen on a port (one open to the network) and a preview of
Meitapo's own; the engine's containers are scripted (running, healthy, over, down). The panel is opened from the
project's menu: the groups, the details of each kind, the addresses, the output that follows a running
container and stops following one that is over, the read that stops when the panel is closed, an engine that
does not answer, the user's presses (stop a program, stop, start and restart a container: the line that says what
will happen, Escape and "Never mind" that change nothing, what the engine said when it would not), a container's output
explained by the model only after a press and after the text that goes is shown (secrets hidden and counted, noted in
the ledger), a project with nothing, then the look at the owner's settings (size 15, Ukrainian, dark, teal).
Exit code 0 when every check passes.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Collection
from pathlib import Path

import httpx
from webkit_driver import Report, Window, settle, start_core

from meitapo import running, tomodel
from meitapo.app.chat import Message
from meitapo.app.explainer import Explainer
from meitapo.app.preview import PreviewService

LISTEN = (
    "import socket, sys, time\n"
    "s = socket.socket(); s.bind((sys.argv[1], 0)); s.listen(); print(s.getsockname()[1], flush=True)\n"
    "time.sleep(300)\n"
)  # fmt: skip
COMPOSE = "com.docker.compose.project.working_dir"
ROWS = "document.querySelectorAll('.running .item').length"
SIDE = "(document.querySelector('.running .side')?.textContent || '')"
LOG = "(document.querySelector('.running .side .log')?.textContent || '')"
ESCAPE = "document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))"


def box(name: str, folder: Path, state: str = "running", health: str = "", ports: dict | None = None, service: str = "") -> dict:
    said: dict = {"Status": state, "StartedAt": "2026-12-17T08:30:00.000000000Z" if state != "created" else "0001-01-01T00:00:00Z"}
    if health:
        said["Health"] = {"Status": health, "Log": []}
    return {
        "id": (name.encode().hex() * 64)[:64], "name": f"/{name}", "image": "postgres:16-alpine", "state": said,
        "labels": {COMPOSE: str(folder), "com.docker.compose.service": service}, "mounts": [], "ports": ports or {},
    }  # fmt: skip


SAID = ("The database ", "started and is ", "ready for connections.")


class Model:
    """A model server that streams its answer slowly enough to be watched."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.content.decode())
        return httpx.Response(200, content=self.stream())

    async def stream(self):
        for piece in SAID:
            yield f"data: {json.dumps({'choices': [{'delta': {'content': piece}}]})}\n\n".encode()
            await asyncio.sleep(0.3)
        yield b"data: [DONE]\n\n"


class Engines:
    """docker as `running.run` would answer; `boxes` is what it has, `logs` what each container printed."""

    def __init__(self, boxes: list[dict]) -> None:
        self.boxes = boxes
        self.logs: dict[str, str] = {}
        self.down = ""
        self.refuse = ""  # what the engine says when it will not start or stop
        self.asked: list[list[str]] = []

    def which(self, name: str) -> str | None:
        return "/usr/bin/docker" if name == "docker" else None

    def __call__(self, argv: list[str], timeout: float, merge: bool = False) -> subprocess.CompletedProcess[str]:
        self.asked.append(argv)
        if self.down:
            return subprocess.CompletedProcess(argv, 1, "", self.down)
        if argv[1] == "ps":
            return subprocess.CompletedProcess(argv, 0, "".join(f"{b['id']}\n" for b in self.boxes), "")
        if argv[1:3] == ["container", "inspect"]:
            return subprocess.CompletedProcess(argv, 0, "".join(json.dumps(b) + "\n" for b in self.boxes), "")
        if argv[1] == "logs":
            return subprocess.CompletedProcess(argv, 0, self.logs.get(argv[-1], ""), "")
        if argv[1] in ("start", "stop", "restart"):
            if self.refuse:
                return subprocess.CompletedProcess(argv, 1, "", self.refuse)
            for b in self.boxes:
                if b["id"] == argv[2]:
                    b["state"]["Status"] = "exited" if argv[1] == "stop" else "running"
            return subprocess.CompletedProcess(argv, 0, argv[2] + "\n", "")
        raise AssertionError(argv)

    def pressed(self, what: str) -> list[list[str]]:
        return [a for a in self.asked if a[1] == what]

    def reads_of_log(self, container: str) -> int:
        return sum(1 for a in self.asked if a[1] == "logs" and a[-1] == container)


class Watching(running.Watcher):
    """The check's core is this process: the programs it starts are its children, which a real run leaves out."""

    def __init__(self, engines: Engines) -> None:
        super().__init__(runner=engines, which=engines.which)
        self.looks = 0

    def look(self, folder: Path, skip: Collection[int] | None = None) -> running.Running:
        self.looks += 1
        return super().look(folder, {os.getpid()})

    def stop_program(self, folder: Path, pid: int, started: float, skip: Collection[int] | None = None) -> None:
        super().stop_program(folder, pid, started, {os.getpid()})


def listener(folder: Path, host: str) -> tuple[subprocess.Popen, int]:
    process = subprocess.Popen([sys.executable, "-c", LISTEN, host], cwd=folder, stdout=subprocess.PIPE, text=True)
    assert process.stdout is not None
    return process, int(process.stdout.readline())


def open_running(window: Window, label: str = "What's running…", button: str = "Project:") -> None:
    window.ev(f"document.querySelector(\".list header .round[aria-label^='{button}']\").click()")
    window.until("!!document.querySelector('[role=menu]')")
    window.click_text("[role=menuitem]", label)
    window.until("!!document.querySelector('.running')")


def row(window: Window, name: str) -> None:
    window.ev(f"[...document.querySelectorAll('.running .item')].find((r) => r.textContent.includes({json.dumps(name)})).click()")


def main(out: Path) -> int:
    report = Report()
    started: list[subprocess.Popen] = []
    core = None
    window = Window(1400, 820)
    try:
        folder = out / "shop"
        (folder / "web").mkdir(parents=True)
        (folder / "index.html").write_text("<h1>Shop</h1>")
        empty = out / "notes"
        empty.mkdir()
        db = box("shop-db-1", folder, health="healthy", service="db", ports={"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5433"}]})
        web = box("shop-web-1", folder, service="web", ports={"80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}, {"HostIp": "::", "HostPort": "8080"}]})
        done = box("shop-migrate-1", folder, state="exited", service="migrate")
        engines = Engines([db, web, done])
        engines.logs[db["id"]] = "\x1b[32mLOG\x1b[0m:  database system is ready\nDB_PASSWORD=hunter2pw\n"
        engines.logs[done["id"]] = "applied 3 migrations\n"
        watcher = Watching(engines)
        model = Model()
        tomodel.configure(tomodel.Gate(out / "sent.jsonl"))  # every request to the model is hidden and noted, as in the app
        core = start_core(
            out / "running", running=watcher, previews=lambda bus: PreviewService(bus=bus),
            explainer=lambda bus: Explainer(
                bus, lambda: "http://model", lambda: ("qwen3-1.7b", 8192), root=out / "running" / "explanations",
                client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
            ),
        )  # fmt: skip
        project = core.chats.new_project(str(folder), "Shop")
        other = core.chats.new_project(str(empty), "Notes")
        chats = {}
        for p in (project, other):
            chat = core.chats.create(project=p.id)
            chat.messages += [Message(role="user", content="hello"), Message(role="assistant", content="Hi.", status="done")]
            chat.title = f"Hello {p.name}"
            core.chats._touch(chat)
            chats[p.id] = chat.id

        near, near_port = listener(folder, "127.0.0.1")
        wide, wide_port = listener(folder / "web", "0.0.0.0")
        started += [near, wide]
        assert core.previews is not None
        core.previews.start(project_id=project.id, title="Shop", folder=folder, shown="~/shop", kind="static")

        window.open(core, chats[project.id])
        open_running(window)
        window.until(f"{ROWS} === 6")
        groups = window.ev("[...document.querySelectorAll('.running .list h3')].map((h) => h.textContent.trim())")
        report.check("previews, programs and containers are listed in their groups", groups == ["Meitapo previews", "Programs", "Containers"], str(groups))
        report.check("one preview, two programs and three containers", window.ev(ROWS) == 6)
        report.check("the first is shown by itself, with its address", window.until(f"{SIDE}.includes('http://127.0.0.1:')", timeout=12) and "Shop" in window.ev(SIDE))
        window.snap(out / "shots" / "running-preview.png")

        row(window, "python")
        window.until(f"{SIDE}.includes('PID')")
        text = window.ev(SIDE)
        report.check("a program shows its command, its folder and its address", "-c" in text and "the project's root" in text and f"127.0.0.1:{near_port}" in text, text[:200])
        report.check("and says it was not started here, with no output of its own", "not started by Meitapo" in text and window.ev(LOG) == "" and window.ev("!document.querySelector('.running .side .log')"))
        link = window.ev("(() => { const a = document.querySelector('.running .side a'); return [a.getAttribute('href'), a.target, a.rel]; })()")
        report.check("the address opens in the system's browser, in a page of its own", link == [f"http://127.0.0.1:{near_port}", "_blank", "noopener noreferrer"], str(link))
        rows = window.ev("[...document.querySelectorAll('.running .item')].map((r) => r.textContent)")
        wide_row = next(r for r in rows if f":{wide_port}" in r)
        report.check("a program in a folder below is listed too", f":{wide_port}" in wide_row)
        window.ev(f"[...document.querySelectorAll('.running .item')].find((r) => r.textContent.includes(':{wide_port}')).click()")
        window.until(f"{SIDE}.includes('{wide_port}')")
        report.check("a program open to the network says so", "open to the network" in window.ev(SIDE) and "web" in window.ev(SIDE))
        window.snap(out / "shots" / "running-program.png")

        row(window, "shop-db-1")
        window.until(f"{LOG}.includes('system is ready')")
        report.check("a container shows its image, service, state, health and its output", all(w in window.ev(SIDE) for w in ("postgres:16-alpine", "db", "running", "healthy", ":5433")))
        report.check("its output has no colour codes", "\x1b" not in window.ev(LOG) and "LOG:" in window.ev(LOG), repr(window.ev(LOG)))
        engines.logs[db["id"]] += "checkpoint complete\n"
        report.check("a running container's output follows", window.until(f"{LOG}.includes('checkpoint complete')", timeout=8))
        window.ev(  # every moment the output is empty or says it is being read: a sample every so often could miss one
            "(() => { window.__blank = 0; new MutationObserver(() => { const el = document.querySelector('.running .side .log');"
            " if (el && /^(Reading the output|Nothing has been printed|$)/.test(el.textContent.trim())) window.__blank++; })"
            ".observe(document.querySelector('.running'), { subtree: true, childList: true, characterData: true }); return true; })()"
        )
        settle(7)  # a read of the list comes every five seconds
        blank = window.ev("window.__blank")
        report.check("the output does not blink empty when the list is read again", blank == 0, f"{blank} times empty")
        window.snap(out / "shots" / "running-container.png")

        row(window, "shop-migrate-1")
        window.until(f"{LOG}.includes('applied 3 migrations')")
        report.check("one that is over says so", "exited" in window.ev(SIDE))
        reads = engines.reads_of_log(done["id"])
        settle(7)
        report.check("and its output is read once, not again and again", engines.reads_of_log(done["id"]) == reads, f"{reads} -> {engines.reads_of_log(done['id'])}")

        before = len(engines.boxes)
        engines.boxes.append(box("shop-cache-1", folder, service="cache"))
        window.ev("document.querySelector(\".running [aria-label='Refresh']\").click()")
        report.check("a new container appears on a refresh", window.until(f"{ROWS} === {6 + 1}"))
        engines.boxes.pop()
        report.check("and goes when it is gone, with no press, within the interval", window.until(f"{ROWS} === 6", timeout=12) and before == len(engines.boxes))

        engines.down = "permission denied while trying to connect to the Docker daemon socket"
        window.ev("document.querySelector(\".running [aria-label='Refresh']\").click()")
        window.until("!!document.querySelector('.running .engine')")
        report.check("an engine that does not answer is said to be down, the rest stays", "docker does not answer: permission denied" in window.ev("document.querySelector('.running .engine').textContent") and window.ev(ROWS) == 3, str(window.ev(ROWS)))
        engines.down = ""
        window.ev("document.querySelector(\".running [aria-label='Refresh']\").click()")
        window.until("!document.querySelector('.running .engine')")


        # the user's presses (decision 124)
        ACT = ".running .side .act"
        BUTTONS = f"[...document.querySelectorAll('{ACT} .btn')].map((b) => b.textContent.trim())"
        ASK = f"(document.querySelector('{ACT} .ask')?.textContent || '')"
        row(window, "python")
        window.until(f"{SIDE}.includes('PID')")
        row(window, "shop-db-1")
        window.until(f"{LOG}.includes('system is ready')")
        report.check("a running container offers Stop and Restart, nothing is done yet", window.ev(BUTTONS) == ["Stop", "Restart"] and not engines.pressed("stop"), str(window.ev(BUTTONS)))
        window.click_text(f"{ACT} .btn", "Stop")
        window.until(f"{ASK}.length > 0")
        report.check("a press first says what will happen, with the container's name", "shop-db-1" in window.ev(ASK) and "ten seconds" in window.ev(ASK), window.ev(ASK))
        report.check("and the engine has not been told", not engines.pressed("stop"))
        window.snap(out / "shots" / "running-ask.png")
        window.click_text(f"{ACT} .btn", "Never mind")
        window.until(f"{ASK} === ''")
        report.check("\"Never mind\" changes nothing", not engines.pressed("stop") and window.ev(BUTTONS) == ["Stop", "Restart"])
        window.click_text(f"{ACT} .btn", "Stop")
        window.until(f"{ASK}.length > 0")
        window.ev(ESCAPE)
        window.until(f"{ASK} === ''")
        report.check("Escape answers the line first and leaves the panel open", window.ev("!!document.querySelector('.running')") and not engines.pressed("stop"))
        window.click_text(f"{ACT} .btn", "Stop")
        window.until(f"{ASK}.length > 0")
        window.click_text(f"{ACT} .btn", "Stop")
        window.until(f"{SIDE}.includes('exited') && {BUTTONS}.length === 1")
        report.check("the engine is asked for that container, by its id, and it shows as over", engines.pressed("stop") == [["/usr/bin/docker", "stop", db["id"]]] and window.ev(BUTTONS) == ["Start"], str(engines.pressed("stop")))
        engines.refuse = "Bind for 127.0.0.1:5433 failed: port is already allocated"
        window.click_text(f"{ACT} .btn", "Start")
        window.until(f"{ASK}.length > 0")
        window.click_text(f"{ACT} .btn", "Start")
        window.until(f"!!document.querySelector('{ACT} .note.warn')")
        report.check("what the engine said when it would not is shown", "port is already allocated" in window.ev(f"document.querySelector('{ACT} .note.warn').textContent"), window.ev(f"document.querySelector('{ACT} .note.warn').textContent"))
        engines.refuse = ""
        window.click_text(f"{ACT} .btn", "Start")
        window.until(f"{ASK}.length > 0")
        window.click_text(f"{ACT} .btn", "Start")
        window.until(f"{BUTTONS}.includes('Restart')")
        report.check("a container that is over is started again", engines.pressed("start") == [["/usr/bin/docker", "start", db["id"]]] * 2)


        # the model explains an output, on a press (decision 125)
        EXPLAIN = ".running .side section.explain"
        row(window, "shop-db-1")
        window.until(f"{LOG}.includes('system is ready')")
        window.click_text(f"{EXPLAIN} .btn", "Explain the output…")
        window.until(f"!!document.querySelector('{EXPLAIN} .sheet')")
        sheet = window.ev(f"document.querySelector('{EXPLAIN} .sheet').textContent")
        report.check("a press shows what would go to the model, and nothing has gone", "will go to the model" in sheet and "Nothing is sent until you press" in sheet and model.asked == [], sheet[:160])
        report.check("the obvious secret is said to be hidden, with how many", "Hidden: passwords ×1" in sheet and "Only the obvious is hidden" in sheet, sheet)
        window.ev(f"document.querySelector('{EXPLAIN} details').open = true")
        goes = window.ev(f"document.querySelector('{EXPLAIN} .goes').textContent")
        report.check("what goes is shown whole, the secret already out of it", "DB_PASSWORD=[hidden: password]" in goes and "hunter2pw" not in goes and "system is ready" in goes, goes)
        window.snap(out / "shots" / "running-explain-sheet.png")
        window.click_text(f"{EXPLAIN} .btn", "Never mind")
        window.until(f"!document.querySelector('{EXPLAIN} .sheet')")
        report.check("\"Never mind\" sends nothing", model.asked == [])
        window.click_text(f"{EXPLAIN} .btn", "Explain the output…")
        window.until(f"!!document.querySelector('{EXPLAIN} .sheet')")
        window.click_text(f"{EXPLAIN} .btn", "Send to the model")
        report.check("the words come as they are written", window.until(f"document.querySelector('{EXPLAIN}').textContent.includes('The database started')", timeout=10))
        window.until(f"document.querySelector('{EXPLAIN}').textContent.includes('ready for connections.')", timeout=10)
        window.until(f"document.querySelector('{EXPLAIN}').textContent.includes('went to the model')", timeout=10)
        report.check("the model got the text that was shown, never the password", len(model.asked) == 1 and "hunter2pw" not in model.asked[0] and "[hidden: password]" in model.asked[0] and "shop-db-1" in model.asked[0])
        notes = [json.loads(line) for line in (out / "sent.jsonl").read_text().splitlines()]
        report.check("and it is written down as a request with a password hidden, without the password", [(n["purpose"], n["hidden"]) for n in notes] == [("log", {"password": 1})] and "hunter2pw" not in (out / "sent.jsonl").read_text(), str(notes))
        report.check("the answer stays after the button is pressed again", window.ev(f"[...document.querySelectorAll('{EXPLAIN} .btn')].map((b) => b.textContent.trim())") == ["Explain again…"])
        window.snap(out / "shots" / "running-explained.png")

        row(window, "python")
        window.until(f"{SIDE}.includes('PID')")
        window.click_text(f"{ACT} .btn", "Stop")
        window.until(f"{ASK}.length > 0")
        report.check("a program's line says it is only asked to end and may lose what it did not save", "PID" in window.ev(ASK) and "never stopped by force" in window.ev(ASK), window.ev(ASK))
        report.check("nothing has been stopped yet", near.poll() is None and wide.poll() is None)
        window.click_text(f"{ACT} .btn", "Never mind")
        window.until(f"{ASK} === ''")
        window.click_text(f"{ACT} .btn", "Stop")
        window.until(f"{ASK}.length > 0")
        window.click_text(f"{ACT} .btn", "Stop")
        window.until(f"{ROWS} === 5", timeout=15)
        gone = [x for x in (near, wide) if x.poll() is not None]
        report.check("the program that was chosen ends, the other is left", len(gone) == 1 and window.ev(ROWS) == 5, f"{len(gone)} ended")
        window.snap(out / "shots" / "running-after-stop.png")

        window.ev(ESCAPE)
        report.check("Escape goes back", window.until("!document.querySelector('.running')"))
        settle(0.3)
        looks = watcher.looks
        settle(7)
        report.check("a closed panel reads nothing", watcher.looks == looks, f"{looks} -> {watcher.looks}")

        window.open(core, chats[other.id])
        open_running(window)
        window.until("!!document.querySelector('.running .empty')")
        report.check("a project with nothing says so", "Nothing is running" in window.ev("document.querySelector('.running .empty').textContent") and window.ev(ROWS) == 0)
        window.snap(out / "shots" / "running-empty.png")
        window.ev(ESCAPE)
        window.until("!document.querySelector('.running')")
        problems = window.problems()
        report.check("no content-policy or script errors", problems == [], str(problems))

        # the owner's look: size 15 zooms the page; Ukrainian, dark, teal
        look = {"appearance": {"language": "uk", "theme": "dark", "accent": "teal", "size": 15}}
        (out / "running" / "settings.json").write_text(json.dumps(look))
        window.open(core, chats[project.id])
        open_running(window, "Що запущено…", "Проєкт")
        window.until(f"{ROWS} === 5")
        row(window, "shop-db-1")
        window.until(f"{LOG}.includes('system is ready')")
        window.click_text(".running .side .act .btn", "Зупинити")
        window.until("!!document.querySelector('.running .side .act .ask')")
        window.click_text(".running .side section.explain .btn", "Пояснити вивід…")
        window.until("!!document.querySelector('.running .side section.explain .sheet')")
        settle(0.5)
        fits = window.ev(
            "(() => { const h = document.querySelector('.running header'); const s = document.querySelector('.running .side').getBoundingClientRect();"
            " const l = document.querySelector('.running .list'); return h.scrollWidth <= h.clientWidth + 1 && s.right <= innerWidth + 1 && s.width > 300 && l.scrollWidth <= l.clientWidth + 1; })()"
        )
        report.check("at size 15 the header, the list and the details fit the window", fits)
        report.check("in the interface's language", "працює" in window.ev(SIDE) and "справний" in window.ev(SIDE), window.ev(SIDE)[:120])
        report.check("the line before a press is in it too, and fits", "Рушій зупинить контейнер" in window.ev(SIDE) and window.ev("document.querySelector('.running .side').scrollWidth <= document.querySelector('.running .side').clientWidth + 1"))
        report.check("the text before the model is asked is in it too, and fits", "Моделі піде" in window.ev(SIDE) and window.ev("(() => { const e = document.querySelector('.running .side section.explain'); return e.scrollWidth <= e.clientWidth + 1; })()"))
        window.snap(out / "shots" / "running-uk-dark-15.png")
        row(window, "python")
        window.until(f"{SIDE}.includes('PID')")
        window.snap(out / "shots" / "running-uk-dark-15-program.png")
        problems = window.problems()
        report.check("no errors there either", problems == [], str(problems))
    finally:
        for process in started:
            process.kill()
            process.wait()
        window.close()
        if core is not None:
            if core.previews is not None:
                for view in core.previews.views():
                    if view["state"] in ("starting", "running"):
                        core.previews.stop(view["id"])
            core.stop()
        settle(0.2)
    return report.finish()


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.exit(main(Path(sys.argv[1]).resolve()))
    with tempfile.TemporaryDirectory(prefix="meitapo-ui-", dir="/var/tmp") as folder:
        sys.exit(main(Path(folder)))
