"""What runs for a project (decision 118): programs of the user's own that listen in its folder, and the
containers that belong to it. Programs are real child processes; the container engines are scripted."""

from __future__ import annotations

import json
import os
import shlex
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import psutil
import pytest
from fastapi.testclient import TestClient

from meitapo import running, tomodel
from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.explainer import Explainer
from meitapo.app.preview import PreviewService
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.errors import Refusal
from test_explain import Model, explainer, said

LISTEN = (
    "import socket, sys, time\n"
    "s = socket.socket()\n"
    "if len(sys.argv) > 1: s.bind((sys.argv[1], 0)); s.listen(); print(s.getsockname()[1], flush=True)\n"
    "else: print(0, flush=True)\n"
    "time.sleep(60)\n"
)  # fmt: skip


STUBBORN = "import signal\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n" + LISTEN  # a program that ignores the polite stop


@pytest.fixture
def started() -> Iterator[list[subprocess.Popen]]:
    found: list[subprocess.Popen] = []
    yield found
    for process in found:
        process.kill()
        process.wait()


def program(
    started: list[subprocess.Popen], cwd: Path, host: str | None = "127.0.0.1", script: str = LISTEN
) -> tuple[int, int]:
    """A real process in `cwd` that listens on a port of `host` (or on none); its pid and port."""
    argv = [sys.executable, "-c", script, *([host] if host else [])]
    process = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, text=True)
    started.append(process)
    assert process.stdout is not None
    return process.pid, int(process.stdout.readline())


# -- programs ------------------------------------------------------------------------------------------


def test_a_program_listening_in_the_folder_is_found(tmp_path: Path, started: list[subprocess.Popen]):
    project = tmp_path / "shop"
    project.mkdir()
    pid, port = program(started, project)
    found = [p for p in running.programs(project)[0] if p.pid == pid]
    assert len(found) == 1
    one = found[0]
    assert (one.folder, one.listens[0].port, one.listens[0].url) == (".", port, f"http://127.0.0.1:{port}")
    assert not one.listens[0].public
    assert "python" in one.name.lower() and one.started <= time.time()


def test_one_in_a_folder_below_says_which(tmp_path: Path, started: list[subprocess.Popen]):
    (tmp_path / "shop" / "web").mkdir(parents=True)
    pid, _ = program(started, tmp_path / "shop" / "web")
    assert [p.folder for p in running.programs(tmp_path / "shop")[0] if p.pid == pid] == ["web"]


def test_one_in_another_folder_is_not_the_projects(tmp_path: Path, started: list[subprocess.Popen]):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop-old").mkdir()  # the name starts as the project's does: the folder is not inside it
    pid, _ = program(started, tmp_path / "shop-old")
    assert pid not in [p.pid for p in running.programs(tmp_path / "shop")[0]]


def test_one_that_listens_nowhere_is_not_listed(tmp_path: Path, started: list[subprocess.Popen]):
    pid, _ = program(started, tmp_path, host=None)
    assert pid not in [p.pid for p in running.programs(tmp_path)[0]]


def test_Meitapos_own_processes_are_left_to_their_own_lists(tmp_path: Path, started: list[subprocess.Popen]):
    """A preview it started is listed as a preview, not twice."""
    pid, _ = program(started, tmp_path)
    assert pid not in [p.pid for p in running.programs(tmp_path, skip={pid})[0]]


def test_one_open_to_the_network_says_so(tmp_path: Path, started: list[subprocess.Popen]):
    pid, port = program(started, tmp_path, host="0.0.0.0")
    one = next(p for p in running.programs(tmp_path)[0] if p.pid == pid)
    assert one.listens[0].public and one.listens[0].url == f"http://127.0.0.1:{port}"  # here it is reached on loopback


def test_a_path_in_the_command_is_enough(tmp_path: Path, started: list[subprocess.Popen]):
    """A service started from another folder with the project's script named in full."""
    (tmp_path / "shop").mkdir()
    script = tmp_path / "shop" / "serve.py"
    script.write_text(LISTEN)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    process = subprocess.Popen([sys.executable, str(script), "127.0.0.1"], cwd=elsewhere, stdout=subprocess.PIPE, text=True)
    started.append(process)
    assert process.stdout is not None
    process.stdout.readline()
    one = next(p for p in running.programs(tmp_path / "shop")[0] if p.pid == process.pid)
    assert one.folder == "."


def test_a_command_is_shown_with_the_projects_paths_short(tmp_path: Path, started: list[subprocess.Popen], monkeypatch: pytest.MonkeyPatch):
    """The paths of the project are read from its own folder, and the user's home is `~`."""
    (tmp_path / "shop").mkdir()
    script = tmp_path / "shop" / "serve.py"
    script.write_text(LISTEN)
    process = subprocess.Popen([sys.executable, str(script), "127.0.0.1"], cwd=tmp_path, stdout=subprocess.PIPE, text=True)
    started.append(process)
    assert process.stdout is not None
    process.stdout.readline()
    monkeypatch.setenv("HOME", str(tmp_path))  # where `~` is
    one = next(p for p in running.programs(tmp_path / "shop")[0] if p.pid == process.pid)
    assert one.command.endswith("serve.py 127.0.0.1") and str(tmp_path) not in one.command, one.command
    assert one.command.split()[-2] == "serve.py"


# -- containers ----------------------------------------------------------------------------------------


def box(
    name: str, state: str = "running", started: str = "2026-12-17T10:00:00.123456789Z", health: str = "", **fields: object
) -> dict:
    """What the inspect template prints for one container. A container with no health check has no `Health`:
    the real docker fails a template that names it (found with a real container)."""
    said: dict = {"Status": state, "StartedAt": started, "Pid": 1}
    if health:
        said["Health"] = {"Status": health, "Log": []}
    return {
        "id": (name.encode().hex() * 64)[:64], "name": f"/{name}", "image": "postgres:16", "state": said,
        "labels": {}, "mounts": [], "ports": {}, **fields,
    }  # fmt: skip


class Engines:
    """docker and podman as `run` would answer: `boxes` is what each one has."""

    def __init__(self, docker: list[dict] | None = None, podman: list[dict] | None = None) -> None:
        self.have = {"docker": docker, "podman": podman}
        self.down: dict[str, str] = {}
        self.log = "line one\nline two\n"
        self.last_said = "2026-12-17T10:00:02Z"  # when the last line of it was written
        self.refuse_action = ""  # what the engine says when it will not start or stop
        self.asked: list[list[str]] = []

    def which(self, name: str) -> str | None:
        return f"/usr/bin/{name}" if self.have.get(name) is not None else None

    def __call__(self, argv: list[str], timeout: float, merge: bool = False) -> subprocess.CompletedProcess[str]:
        self.asked.append(argv)
        engine = Path(argv[0]).name
        if engine in self.down:
            return subprocess.CompletedProcess(argv, 1, "", self.down[engine])
        mine = self.have[engine] or []
        if argv[1:3] == ["ps", "-aq"] or argv[1] == "ps":
            return subprocess.CompletedProcess(argv, 0, "".join(f"{c['id']}\n" for c in mine), "")
        if argv[1:3] == ["container", "inspect"]:
            wanted = [a for a in argv if len(a) == 64 and all(h in "0123456789abcdef" for h in a)]
            return subprocess.CompletedProcess(argv, 0, "".join(json.dumps(c) + "\n" for c in mine if c["id"] in wanted), "")
        if argv[1] == "logs":
            if "--timestamps" in argv:
                return subprocess.CompletedProcess(argv, 0, f"{self.last_said} line two\n" if self.log else "", "")
            return subprocess.CompletedProcess(argv, 0, self.log, "")
        if argv[1] in ("start", "stop", "restart"):
            return subprocess.CompletedProcess(argv, 1 if self.refuse_action else 0, argv[2] + "\n", self.refuse_action)
        raise AssertionError(argv)


def watch(engines: Engines) -> running.Watcher:
    return running.Watcher(runner=engines, which=engines.which)


COMPOSE = "com.docker.compose.project.working_dir"


def test_says_which_of_the_started_containers_fell(tmp_path: Path):
    """`docker compose up -d` exits 0 as soon as the containers were started; one that cannot work dies a second later."""
    labels = {COMPOSE: str(tmp_path)}
    boxes = [
        box("db", labels=labels), box("worker", labels=labels), box("loop", labels=labels), box("migrate", labels=labels),
        box("old", "exited", "2026-12-16T10:00:00Z", labels=labels),  # fell yesterday: not this command's
        box("other", "exited", labels={COMPOSE: "/elsewhere"}),
    ]  # fmt: skip
    engines = Engines(docker=boxes)
    looks = 0

    def later(argv: list[str], timeout: float, merge: bool = False) -> subprocess.CompletedProcess[str]:
        nonlocal looks
        looks += argv[1] == "ps"
        if looks == 2:
            boxes[1]["state"] |= {"Status": "exited", "ExitCode": 2}
            boxes[2]["state"] |= {"StartedAt": "2026-12-17T10:00:03Z"}  # started again by its restart policy
            boxes[3]["state"] |= {"Status": "exited", "ExitCode": 0}  # a job that did its work
        return engines(argv, timeout, merge)

    watcher = running.Watcher(runner=later, which=engines.which)
    seen = watcher.after_start(tmp_path, since=running._epoch("2026-12-17T10:00:00Z"), wait=0.3, step=0.05)
    assert [c.name for c in seen.up] == ["db"] and [c.name for c in seen.finished] == ["migrate"]
    assert [(c.name, c.exit_code, log) for c, log in seen.fell] == [("worker", 2, engines.log), ("loop", 0, engines.log)]


@pytest.mark.parametrize(
    ("enforcing", "confined", "kind", "kept"),
    [
        (True, "system_u:system_r:container_t:s0:c1,c2", "user_home_t", ("/app",)),
        (True, "system_u:system_r:container_t:s0:c1,c2", "container_file_t", ()),  # mounted with `:z`: relabelled
        (True, "", "user_home_t", ()),  # the engine does not confine it
        (False, "system_u:system_r:container_t:s0:c1,c2", "user_home_t", ()),
        (True, "system_u:system_r:container_t:s0:c1,c2", "", ()),  # no label, or not told: nothing is claimed
    ],
)
def test_knows_a_folder_the_system_keeps_a_container_from_reading(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enforcing: bool, confined: str, kind: str, kept: tuple[str, ...]
):
    """Fedora and its like: a folder of the user's home mounted in a container is not readable there, for root either.
    The program says "permission denied" or "no module named", as if its own code were wrong."""
    monkeypatch.setattr(running, "_enforcing", lambda: enforcing)
    monkeypatch.setattr(running, "_label", lambda path: kind)
    one = box("app", mounts=[
        {"Type": "bind", "Source": str(tmp_path), "Destination": "/app"}, {"Type": "volume", "Source": "/v", "Destination": "/data"},
    ], label=confined)  # fmt: skip
    (seen,) = watch(Engines([one])).look(tmp_path).containers
    assert seen.kept_out == kept


def test_what_a_container_ran_is_read_and_not_sent_to_the_window(tmp_path: Path):
    """Its program and arguments, as the engine started it. They may hold a password (`redis-server --requirepass ...`)
    and the window has no use for them."""
    here = {COMPOSE: str(tmp_path)}
    engines = Engines(docker=[box("worker", labels=here, ran=["arq", ["run", "app.main:app"]]), box("old", labels=here)])
    seen = {c.name: c for c in running.Watcher(runner=engines, which=engines.which).look(tmp_path).containers}
    assert seen["worker"].ran == ("arq", "run", "app.main:app") and seen["old"].ran == ()
    assert "app.main:app" not in seen["worker"].model_dump_json()


def test_a_command_that_started_no_container_is_not_waited_for(tmp_path: Path):
    engines = Engines(docker=[box("db", started="2026-12-16T10:00:00Z", labels={COMPOSE: str(tmp_path)})])
    began = time.monotonic()
    seen = watch(engines).after_start(tmp_path, since=running._epoch("2026-12-17T10:00:00Z"), wait=30)
    assert time.monotonic() - began < 5 and seen == running.Started()


@pytest.fixture
def ports() -> Iterator[dict[str, int]]:
    """Ports of this computer as an engine publishes them: `served` has a server that waits for a request; behind `shut`
    nothing listens in the container, and the engine's own proxy takes the connection and drops it; `refused` is the same
    with an engine that has no proxy."""
    served, shut, refused = socket.create_server(("127.0.0.1", 0)), socket.create_server(("127.0.0.1", 0)), socket.socket()
    refused.bind(("127.0.0.1", 0))

    def drop() -> None:
        while True:
            try:
                shut.accept()[0].close()
            except OSError:
                return

    threading.Thread(target=drop, daemon=True).start()
    yield {name: s.getsockname()[1] for name, s in (("served", served), ("shut", shut), ("refused", refused))}
    for one in (served, shut, refused):
        one.close()


def ago(seconds: float) -> str:
    """An engine's time, `seconds` before now."""
    return datetime.fromtimestamp(time.time() - seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def service(name: str, folder: Path, state: str = "running", since: float = 600, code: int = 0, **labels: str) -> dict:
    """A container of the service `name` of the compose file in `folder`, started `since` seconds ago."""
    one = box(name, state, ago(since), labels={
        COMPOSE: str(folder), "com.docker.compose.service": name, "com.docker.compose.oneoff": "False",
        "com.docker.compose.project.config_files": str(folder / "compose.yml"), **labels,
    })  # fmt: skip
    one["state"] |= {"ExitCode": code, "FinishedAt": ago(since - 60) if state == "exited" else "0001-01-01T00:00:00Z"}
    return one


@pytest.mark.parametrize(
    ("command", "up", "words"),
    [
        ("docker compose ps", False, set()),
        ("docker compose -f dev.yml ps -a worker", False, {"-a", "worker"}),
        ("cd app && sudo docker ps | grep web", False, set()),
        ("docker container ls --all", False, {"--all"}),
        ("podman-compose ps", False, set()),
        ("make build && docker compose up -d app", True, {"-d", "app"}),
        ("PATH=/opt/bin:$PATH; podman compose --profile dev up -d", True, {"-d"}),  # a line the app does not read whole
        ("docker compose logs ps", None, set()),
        ("docker exec web ps aux", None, set()),  # the programs in a container
        ("docker compose exec web ps", None, set()),
        ("docker compose down", None, set()),
        ("ps aux", None, set()),
        ("echo docker compose ps", None, set()),
        ("cat > run.sh <<'EOF'\n#!/bin/sh\ndocker compose up -d\nEOF", None, set()),  # writes a script, runs nothing
        ('echo "#!/bin/sh\ndocker compose up -d" > run.sh', None, set()),
        ("cat > compose.yml <<EOF\nservices: {}\nEOF\ndocker compose up -d", True, {"-d"}),
        ("docker compose up -d db && docker compose ps", True, set()),  # the last one says which
    ],
)
def test_knows_a_command_that_asks_about_the_services(command: str, up: bool | None, words: set[str]):
    asks = running.asks(command)
    assert (asks is None) if up is None else (asks is not None and (asks.up, set(asks.words)) == (up, words))


def test_knows_what_a_command_calls_compose_with():
    commands = ("docker compose -f dev.yml ps", "docker-compose up -d", "sudo podman ps -a", "docker container ls")
    said = [asks.compose for command in commands if (asks := running.asks(command))]
    assert said == ["docker compose -f dev.yml", "docker-compose", "podman compose", "docker compose"]


@pytest.mark.parametrize(
    ("command", "entered"),
    [
        ("docker compose exec worker arq --help", [("docker compose", "", "worker", "arq --help")]),
        (
            'docker compose -f dev.yml exec -T -e A=1 --index 2 --workdir=/app worker sh -c "arq --help" 2>&1 || true',
            [("docker compose -f dev.yml", "-e A=1 --workdir=/app", "worker", "sh -c 'arq --help'")],
        ),
        ("cd app && sudo docker exec -it -u me shop-db-1 psql -U me", [("", "-u me", "shop-db-1", "psql -U me")]),
        ("podman container exec web ls; docker-compose exec db ls", [("", "", "web", "ls"), ("docker-compose", "", "db", "ls")]),
        ('docker compose exec -e A=1 app sh -c "echo $HOME; ls"', [("docker compose", "", "app", "")]),  # not read whole: no guess
        ("docker compose exec", []),
        ("docker compose exec -T", []),
        ("docker compose run worker exec x", []),
        ("docker compose logs exec", []),
        ("kubectl exec web -- ls", []),
    ],
)
def test_knows_a_command_that_goes_into_a_container(command: str, entered: list[tuple[str, str, str, str]]):
    """What compose is called with, the options that a new container takes too, the name, the command."""
    found = [(one.compose, shlex.join(one.options), one.name, shlex.join(one.words)) for one in running.enters(command)]
    assert found == entered


def test_knows_the_container_a_command_could_not_go_into(tmp_path: Path):
    """`docker compose exec` says `service "x" is not running` of three things: one that ended, one that loops, and one
    that runs, when it is given the container's name in place of the service's."""
    boxes = [
        service("worker", tmp_path, "exited", code=2), service("loop", tmp_path, "restarting", code=1),
        service("late", tmp_path, "created"), service("app", tmp_path), service("app-run-1", tmp_path, "exited"),
        box("alone", "exited", ago(600), mounts=[{"Type": "bind", "Source": str(tmp_path), "Destination": "/app"}]),
        service("other", Path("/elsewhere"), "exited", code=1),
    ]  # fmt: skip
    boxes[2]["state"]["StartedAt"] = "0001-01-01T00:00:00Z"
    boxes[4]["labels"] |= {"com.docker.compose.service": "app", "com.docker.compose.oneoff": "True"}  # left by `compose run`
    for one in boxes[:4]:
        one["name"] = f"/shop-{one['name'].strip('/')}"
    watcher, now = watch(Engines(boxes)), time.time()

    def shut_out(command: str, since: float = now, output: str = "", cwd: str = ".") -> str | None:
        found = watcher.shut_out(tmp_path, tmp_path / cwd, since, running.enters(command), output)
        return found[1].name if found else None

    assert shut_out("docker compose exec worker ls") == "shop-worker" == shut_out("docker exec shop-worker ls")
    assert shut_out("docker compose exec loop ls") == "shop-loop" and shut_out("docker compose exec late ls") == "shop-late"
    assert shut_out("docker compose exec shop-worker ls") == "shop-worker" and shut_out("docker exec alone ls") == "alone"
    assert shut_out("docker compose exec shop-app ls") == "shop-app" == shut_out("docker exec app ls")  # it runs, by another name
    assert shut_out("docker compose exec app ls") is None and shut_out("docker exec shop-app ls") is None  # these went in
    assert shut_out("docker compose exec app ls && docker compose exec worker ls") == "shop-worker"
    assert shut_out("docker compose exec other ls") is None and shut_out("docker compose exec nothing ls") is None
    # Over since the line began: what ran in it may have ended it, unless the engine says that nothing went in.
    before = now - 3600
    assert shut_out("docker compose exec worker kill 1", before) is None
    assert shut_out("docker compose exec worker ls", before, 'service "worker" is not running') == "shop-worker"
    # A repository of several programs: the service of this name in the folder beside is not the one that was meant.
    boxes.append(service("web", tmp_path / "b", "exited", code=1) | {"name": "/b-web"})
    assert shut_out("docker compose exec web ls", cwd="a") is None and shut_out("docker compose exec web ls", cwd="b") == "b-web"


def test_a_look_says_which_services_do_not_work(tmp_path: Path, ports: dict[str, int]):
    """`docker compose ps` lists what runs: a service that ended or never started is not there, and one whose program died
    under a reloader is "Up"."""
    (tmp_path / "compose.yml").write_text("services:\n" + "".join(f"  {n}:\n    image: x\n" for n in ("db", "web", "worker", "late", "job")))
    boxes = [
        service("db", tmp_path) | {"ports": publishes(ports["served"])},
        service("web", tmp_path) | {"ports": publishes(ports["shut"])},
        service("worker", tmp_path, "exited", code=1),
        service("late", tmp_path, "created", code=128) | {"state": {"Status": "created", "StartedAt": "0001-01-01T00:00:00Z", "ExitCode": 0}},
        service("job", tmp_path, "exited"),
        service("renamed", tmp_path, "exited", code=1),  # the file has no such service any more
        service("db-run-1", tmp_path, "exited", code=1, **{"com.docker.compose.oneoff": "True"}),  # `compose run`
        box("tried", "exited", ago(600), labels={}, mounts=[{"Type": "bind", "Source": str(tmp_path), "Destination": "/app"}]),
        service("other", Path("/elsewhere"), "exited", code=1),
    ]  # fmt: skip
    boxes[7]["state"]["ExitCode"] = 1  # a `docker run` of its own: no service of the file
    now = watch(Engines(boxes)).after_start(tmp_path, since=time.time(), asks=running.asks("docker compose ps"))
    assert [c.service for c in now.up] == ["db"] and [c.service for c in now.finished] == ["job"]
    assert [c.service for c, _ in now.fell] == ["worker", "late"] and [c.service for c, _ in now.silent] == ["web"]
    assert now.failed and now.started == () and now.watched < 2
    assert 500 < time.time() - now.fell[0][0].ended < 580

    named = watch(Engines(boxes)).after_start(tmp_path, since=time.time(), asks=running.asks("docker compose ps db"))
    assert [c.service for c in named.up] == ["db"] and not named.failed and not named.fell


def test_a_service_whose_health_check_fails_is_not_at_work(tmp_path: Path):
    """The engine runs the check every half a minute and keeps what it said; `docker compose ps` shows only `(unhealthy)`."""
    boxes = [service(name, tmp_path) for name in ("app", "web", "db")]
    said = [{"ExitCode": 0, "Output": "fine"}, {"ExitCode": 1, "Output": "Traceback\nNo module named 'requests'\n"}]
    boxes[0]["state"]["Health"] = {"Status": "unhealthy", "FailingStreak": 1, "Log": said}
    boxes[1]["state"]["Health"] = {"Status": "starting", "FailingStreak": 1, "Log": said}  # it has tries left
    boxes[2]["state"]["Health"] = {"Status": "healthy", "FailingStreak": 1, "Log": said}
    now = watch(Engines(boxes)).after_start(tmp_path, since=time.time(), asks=running.asks("docker compose ps"))
    assert [(c.service, says) for c, says in now.unwell] == [("app", "Traceback\nNo module named 'requests'\n")] and now.failed
    assert [c.service for c in now.up] == ["web", "db"] and not now.fell and not now.silent
    assert now.last[boxes[0]["id"]] == now.unwell[0][0].started  # it runs what it was started with
    (app, *_), _ = watch(Engines(boxes)).look(tmp_path).containers, None
    assert app.health == "unhealthy" and "requests" not in app.model_dump_json()

    boxes[0]["state"]["Health"] = {"Status": "unhealthy", "Log": None}  # podman, when it keeps none
    (one,) = watch(Engines(boxes)).after_start(tmp_path, since=time.time(), asks=running.asks("docker compose ps")).unwell
    assert one[1] == ""


def test_an_up_that_starts_nothing_says_what_does_not_work(tmp_path: Path, ports: dict[str, int]):
    """Everything runs already, so the command starts nothing and exits 0; what it was to bring up does not work."""
    boxes = [service("db", tmp_path), service("web", tmp_path) | {"ports": publishes(ports["shut"])}]
    asks = running.asks("docker compose up -d")
    now = watch(Engines(boxes)).after_start(tmp_path, since=time.time(), asks=asks)
    assert [c.service for c in now.up] == ["db"] and [c.service for c, _ in now.silent] == ["web"] and now.started == ()
    boxes[0]["state"]["StartedAt"] = ago(0)  # this one it started; the other was named by no word of it
    now = watch(Engines(boxes)).after_start(
        tmp_path, since=time.time() - 1, asks=running.asks("docker compose up -d db"), wait=0.1, step=0.05
    )  # fmt: skip
    assert [c.service for c in now.up] == ["db"] and not now.silent and now.started == (boxes[0]["id"],)


def test_a_look_started_none_of_those_that_restart_by_themselves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """`restart: always` starts a service that cannot work again and again: a look taken in that second did not do it.
    Another command in the line may have."""
    monkeypatch.setattr(running, "AFTER_START", 0.2)
    boxes = [service("worker", tmp_path, since=0), service("late", tmp_path, "created")]
    boxes[1]["state"]["StartedAt"] = "0001-01-01T00:00:00Z"
    engines, looks = Engines(boxes), 0

    def later(argv: list[str], timeout: float, merge: bool = False) -> subprocess.CompletedProcess[str]:
        nonlocal looks
        looks += argv[1] == "ps"
        if looks == 2:
            boxes[0]["state"] |= {"Status": "restarting"}
            boxes[1]["state"] |= {"Status": "running", "StartedAt": ago(60)}  # started for the first time: it does not loop
        return engines(argv, timeout, merge)

    def seen(command: str) -> running.Started:
        nonlocal looks
        looks = 0
        watcher = running.Watcher(runner=later, which=engines.which)
        return watcher.after_start(tmp_path, since=time.time() - 5, asks=running.asks(command), step=0.05)

    now = seen("docker compose ps | grep worker")
    assert [c.service for c, _ in now.fell] == ["worker"] and [c.service for c in now.up] == ["late"] and now.started == ()
    assert seen("make up && docker compose ps").started == (boxes[0]["id"],)


def test_a_service_is_judged_once_it_has_run_for_a_while(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Started a moment ago by a script or a make target, whose command shows no container: it may die in the next second."""
    monkeypatch.setattr(running, "AFTER_START", 1.0)
    boxes = [service("worker", tmp_path, since=0.4)]
    engines = Engines(boxes)

    def later(argv: list[str], timeout: float, merge: bool = False) -> subprocess.CompletedProcess[str]:
        if time.time() - running._epoch(boxes[0]["state"]["StartedAt"]) > 0.7:
            boxes[0]["state"] |= {"Status": "exited", "ExitCode": 2}
        return engines(argv, timeout, merge)

    now = running.Watcher(runner=later, which=engines.which).after_start(
        tmp_path, since=time.time(), asks=running.asks("docker ps"), step=0.05
    )  # fmt: skip
    assert [c.service for c, _ in now.fell] == ["worker"] and now.watched < 0.9  # not the whole time again


def test_knows_that_no_service_has_a_container(tmp_path: Path):
    """`docker compose ps` of a project that is down shows a header and nothing under it."""
    (tmp_path / "compose.yml").write_text("services:\n  db:\n    image: x\n")

    def none(*boxes: dict, command: str = "docker compose ps", down: bool = False) -> bool:
        engines = Engines(list(boxes))
        engines.down |= {"docker": "Cannot connect to the Docker daemon"} if down else {}
        return watch(engines).after_start(tmp_path, since=time.time(), asks=running.asks(command)).none

    assert none() and none(service("db", Path("/elsewhere")), service("db-run-1", tmp_path, **{"com.docker.compose.oneoff": "True"}))
    assert not none(service("db", tmp_path, "exited"))
    assert not none(command="docker ps")  # it does not say that the project has a compose file
    assert not none(down=True)


def test_the_compose_file_of_another_folder_is_not_asked_about(tmp_path: Path):
    """A repository of several programs, each with its own compose file: a command in one says nothing of the other."""
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    boxes = [service("web", tmp_path / "a"), service("old", tmp_path / "b", "exited", code=1), service("proxy", tmp_path, "exited", code=1)]
    asks = running.asks("docker compose ps")
    now = watch(Engines(boxes)).after_start(tmp_path, since=time.time(), asks=asks, cwd=tmp_path / "a")
    assert [c.service for c in now.up] == ["web"] and [c.service for c, _ in now.fell] == ["proxy"]  # a file above is its own


def publishes(*numbers: int) -> dict:
    return {f"{n}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(n)}] for n in numbers}


@pytest.mark.parametrize(
    ("published", "silent"), [(["served"], False), (["shut"], True), (["refused"], True), (["shut", "served"], False), ([], False)]
)
def test_says_which_container_runs_and_does_not_answer(tmp_path: Path, ports: dict[str, int], published: list[str], silent: bool):
    """A container lives as long as its first process: `uvicorn --reload` outlives the app that died on an import."""
    app = box("app", labels={COMPOSE: str(tmp_path)}, ports=publishes(*(ports[name] for name in published)))
    engines = Engines([app])
    seen = watch(engines).after_start(tmp_path, since=running._epoch("2026-12-17T10:00:00Z"), wait=0.1, step=0.05)
    assert [c.name for c in seen.up] == ([] if silent else ["app"]) and seen.fell == ()
    assert [(c.name, log) for c, log in seen.silent] == ([("app", engines.log)] if silent else [])


def test_one_that_is_still_starting_is_waited_for(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A database that makes its files, a program that compiles: it writes what it does, and answers later."""
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    engines = Engines([box("db", labels={COMPOSE: str(tmp_path)}, ports=publishes(held.getsockname()[1]))])
    engines.last_said = "2999-01-01T00:00:00Z"  # it goes on writing
    threading.Timer(0.5, held.listen).start()
    seen = watch(engines).after_start(tmp_path, since=running._epoch("2026-12-17T10:00:00Z"), wait=0.1, step=0.05)
    assert [c.name for c in seen.up] == ["db"] and seen.silent == () and seen.watched >= 0.4
    held.close()

    monkeypatch.setattr(running, "UNTIL_ANSWERS", 0.3)  # not for ever
    seen = watch(engines).after_start(tmp_path, since=running._epoch("2026-12-17T10:00:00Z"), wait=0.1, step=0.05)
    assert [c.name for c, _ in seen.silent] == ["db"]



def test_a_compose_project_of_the_folder_is_found(tmp_path: Path):
    ours = box("shop-db-1", labels={COMPOSE: str(tmp_path), "com.docker.compose.service": "db"}, health="healthy",
              ports={"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5433"}], "6379/tcp": None})  # fmt: skip
    theirs = box("other-db-1", labels={COMPOSE: str(tmp_path.parent / "other")})
    found = watch(Engines([ours, theirs])).look(tmp_path).containers
    assert [c.name for c in found] == ["shop-db-1"]
    one = found[0]
    assert (one.engine, one.service, one.image, one.state, one.health) == ("docker", "db", "postgres:16", "running", "healthy")
    assert one.running and one.started > 1_700_000_000
    assert [(p.port, p.url, p.public) for p in one.listens] == [(5433, "http://127.0.0.1:5433", False)]


def test_a_container_that_mounts_a_folder_of_the_project_is_found(tmp_path: Path):
    mounted = box("web", mounts=[{"Type": "bind", "Source": str(tmp_path / "web"), "Destination": "/app"}])
    volume = box("data", mounts=[{"Type": "volume", "Source": "/var/lib/docker/volumes/x/_data", "Destination": "/d"}])
    above = box("home", mounts=[{"Type": "bind", "Source": str(tmp_path.parent), "Destination": "/h"}])
    found = watch(Engines([mounted, volume, above])).look(tmp_path).containers
    assert [c.name for c in found] == ["web"]  # one that mounts a place above the project is not about it


def test_one_that_is_over_is_listed_with_how(tmp_path: Path):
    over = box("job", labels={COMPOSE: str(tmp_path)}, state="exited", started="0001-01-01T00:00:00Z")
    one = watch(Engines([over])).look(tmp_path).containers[0]
    assert (one.state, one.running, one.started) == ("exited", False, 0)


def test_ports_on_every_address_are_open_to_the_network(tmp_path: Path):
    wide = box("web", labels={COMPOSE: str(tmp_path)}, ports={
        "80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "8080"}, {"HostIp": "::", "HostPort": "8080"}],
    })  # fmt: skip
    one = watch(Engines([wide])).look(tmp_path).containers[0]
    assert [(p.port, p.url, p.public) for p in one.listens] == [(8080, "http://127.0.0.1:8080", True)]


def test_both_engines_are_asked_and_say_which(tmp_path: Path):
    engines = Engines([box("a", labels={COMPOSE: str(tmp_path)})], [box("b", labels={COMPOSE: str(tmp_path)})])
    seen = watch(engines).look(tmp_path)
    assert [(c.engine, c.name) for c in seen.containers] == [("docker", "a"), ("podman", "b")]
    assert [(e.name, e.state) for e in seen.engines] == [("docker", "ok"), ("podman", "ok")]


def test_an_engine_that_is_not_installed_is_not_mentioned(tmp_path: Path):
    seen = watch(Engines(docker=None, podman=None)).look(tmp_path)
    assert (seen.containers, seen.engines) == ((), ())


def test_an_engine_that_does_not_answer_is_said_to_be_down(tmp_path: Path):
    engines = Engines([])
    engines.down["docker"] = "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is it running?\n"
    seen = watch(engines).look(tmp_path)
    assert [(e.name, e.state) for e in seen.engines] == [("docker", "down")]
    assert "Cannot connect" in seen.engines[0].detail and seen.containers == ()


def test_an_engine_that_hangs_is_down_and_does_not_hold_the_rest(tmp_path: Path):
    def hang(argv: list[str], timeout: float, merge: bool = False) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(argv, timeout)

    seen = running.Watcher(runner=hang, which=lambda name: f"/usr/bin/{name}").look(tmp_path)
    assert {e.state for e in seen.engines} == {"down"}


def test_the_engine_is_never_asked_for_the_environment(tmp_path: Path):
    """A container's environment holds its passwords: the template names the fields it needs, and no more."""
    engines = Engines([box("a", labels={COMPOSE: str(tmp_path)})])
    watch(engines).look(tmp_path)
    inspected = [a for a in engines.asked if "inspect" in a]
    assert inspected and all("--format" in a and not any("Env" in part for part in a) for a in inspected)
    assert all("Config}}" not in part and ".}}" not in part for a in inspected for part in a)  # not the whole object


# -- the output of a container ---------------------------------------------------------------------------


def test_a_containers_output_is_read_through_the_engine(tmp_path: Path):
    ours = box("shop-db-1", labels={COMPOSE: str(tmp_path)})
    engines = Engines([ours])
    engines.log = "\x1b[32mready\x1b[0m\nlistening\n"
    text = watch(engines).log(tmp_path, "docker", ours["id"])
    assert text == "ready\nlistening\n"  # without the colours
    last = engines.asked[-1]
    assert last[1:] == ["logs", "--tail", str(running.LOG_LINES), ours["id"]]  # no shell, no flag from outside


def test_only_the_output_of_the_projects_own_container_is_read(tmp_path: Path):
    theirs = box("other", labels={COMPOSE: str(tmp_path.parent / "other")})
    engines = Engines([theirs])
    with pytest.raises(Refusal) as refused:
        watch(engines).log(tmp_path, "docker", theirs["id"])
    assert refused.value.code == "running.not_here"
    assert not any(a[1] == "logs" for a in engines.asked)


@pytest.mark.parametrize("name", ["--follow", "../x", "abc", "a" * 64 + " --follow", "A" * 64, ""])
def test_a_name_that_is_no_container_id_never_reaches_the_engine(tmp_path: Path, name: str):
    engines = Engines([])
    with pytest.raises(Refusal) as refused:
        watch(engines).log(tmp_path, "docker", name)
    assert refused.value.code == "running.not_here" and not engines.asked


def test_a_long_output_is_cut_at_its_end(tmp_path: Path):
    ours = box("noisy", labels={COMPOSE: str(tmp_path)})
    engines = Engines([ours])
    engines.log = "".join(f"line {n}\n" for n in range(20_000))
    text = watch(engines).log(tmp_path, "docker", ours["id"])
    assert len(text) <= running.LOG_LENGTH and text.endswith("line 19999\n")


# -- through the API -------------------------------------------------------------------------------------


def make_client(
    tmp_path: Path, watcher: running.Watcher | None, previews: PreviewService | None = None, explainer: object = None
):
    project = tmp_path / "shop"
    project.mkdir()
    (project / "index.html").write_text("<h1>Shop</h1>")
    bus = EventBus()
    chats = ChatService(
        bus, lambda: None, root=tmp_path / "chats", policy=lambda: Policy(home=tmp_path),
        changes=ChangeLog(tmp_path / "changes"), language="English",
    )  # fmt: skip
    pid = chats.new_project(str(project), "Shop").id
    ctx = AppContext(
        bus=bus, runtime=ModelRuntime(bus), chats=chats, token="secret", port=8765, static_dir=tmp_path / "static",
        settings_path=tmp_path / "settings.json", running=watcher, previews=previews, explainer=explainer,  # type: ignore[arg-type]
    )  # fmt: skip
    return TestClient(create_app(ctx), base_url="http://127.0.0.1:8765"), pid, project


HEADERS = {TOKEN_HEADER: "secret"}


def test_what_runs_is_read_through_the_api(
    tmp_path: Path, started: list[subprocess.Popen], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(running, "own_tree", lambda: {os.getpid()})  # the program is this test's child, as a preview is
    engines = Engines()
    client, pid, project = make_client(tmp_path, watch(engines), PreviewService())
    here, port = program(started, project)
    ours = box("shop-db-1", labels={COMPOSE: str(project)})
    engines.have["docker"] = [ours]
    with client:
        found = client.get(f"/api/projects/{pid}/running", headers=HEADERS).json()
        assert here in [p["pid"] for p in found["programs"]]
        assert [c["name"] for c in found["containers"]] == ["shop-db-1"] and found["previews"] == []
        log = client.get(f"/api/projects/{pid}/running/containers/docker/{ours['id']}/log", headers=HEADERS)
        assert log.json() == {"log": "line one\nline two\n"}
        refused = client.get(f"/api/projects/{pid}/running/containers/docker/{'0' * 64}/log", headers=HEADERS)
        assert (refused.status_code, refused.json()["code"]) == (404, "running.not_here")
        assert client.get("/api/projects/nothing/running", headers=HEADERS).status_code == 404
        assert client.get(f"/api/projects/{pid}/running").status_code == 403  # no token: refused, as everywhere


def test_the_projects_live_previews_are_in_the_list(tmp_path: Path):
    previews = PreviewService()
    client, pid, project = make_client(tmp_path, watch(Engines()), previews)
    with client:
        started_preview = previews.start(project_id=pid, title="Shop", folder=project, shown="~/shop", kind="static")
        try:
            found = client.get(f"/api/projects/{pid}/running", headers=HEADERS).json()
            assert [p["id"] for p in found["previews"]] == [started_preview.id]
        finally:
            previews.stop(started_preview.id)
        assert client.get(f"/api/projects/{pid}/running", headers=HEADERS).json()["previews"] == []  # over: not running


def test_without_a_watcher_the_panel_is_not_here(tmp_path: Path):
    client, pid, _ = make_client(tmp_path, None)
    with client:
        answer = client.get(f"/api/projects/{pid}/running", headers=HEADERS)
    assert (answer.status_code, answer.json()["code"]) == (404, "running.unavailable")


def test_the_own_process_tree_is_what_is_left_out(started: list[subprocess.Popen], tmp_path: Path):
    pid, _ = program(started, tmp_path)
    assert {os.getpid(), pid} <= running.own_tree()
    assert pid not in [p.pid for p in running.Watcher(runner=Engines(), which=lambda name: None).look(tmp_path).programs]


# -- stopping and starting, by the user's press (decision 124) -------------------------------------------

ALONE = {os.getpid()}  # the test's own children are the "user's programs" here


def seen_started(folder: Path, pid: int) -> float:
    return next(p.started for p in running.programs(folder, ALONE)[0] if p.pid == pid)


def test_a_program_of_the_project_is_stopped_with_the_polite_signal(tmp_path: Path, started: list[subprocess.Popen]):
    pid, _ = program(started, tmp_path)
    running.Watcher(runner=Engines(), which=lambda name: None).stop_program(tmp_path, pid, seen_started(tmp_path, pid), ALONE)
    started[0].wait(timeout=5)
    assert not psutil.pid_exists(pid)  # gone; that it was asked and not killed is the next test


def test_a_program_that_ignores_the_polite_stop_is_not_killed_by_force(tmp_path: Path, started: list[subprocess.Popen]):
    pid, _ = program(started, tmp_path, script=STUBBORN)
    watcher = running.Watcher(runner=Engines(), which=lambda name: None, grace=0.3)
    with pytest.raises(Refusal) as refused:
        watcher.stop_program(tmp_path, pid, seen_started(tmp_path, pid), ALONE)
    assert refused.value.code == "running.would_not_stop"
    assert started[0].poll() is None  # still there: killing it outright is a separate press, not this one


def test_a_program_that_is_not_the_projects_is_never_stopped(tmp_path: Path, started: list[subprocess.Popen]):
    project, elsewhere = tmp_path / "shop", tmp_path / "other"
    project.mkdir(), elsewhere.mkdir()
    pid, _ = program(started, elsewhere)
    when = seen_started(elsewhere, pid)
    with pytest.raises(Refusal) as refused:
        running.Watcher(runner=Engines(), which=lambda name: None).stop_program(project, pid, when, ALONE)
    assert refused.value.code == "running.not_here" and started[0].poll() is None


def test_a_process_that_took_the_number_of_the_one_shown_is_not_stopped(tmp_path: Path, started: list[subprocess.Popen]):
    pid, _ = program(started, tmp_path)
    when = seen_started(tmp_path, pid)
    with pytest.raises(Refusal) as refused:  # the list showed a program that started an hour ago; this one is newer
        running.Watcher(runner=Engines(), which=lambda name: None).stop_program(tmp_path, pid, when - 3600, ALONE)
    assert refused.value.code == "running.not_here" and started[0].poll() is None


def test_Meitapo_and_what_it_started_are_not_stopped_from_the_list(tmp_path: Path, started: list[subprocess.Popen]):
    pid, _ = program(started, tmp_path)
    when = seen_started(tmp_path, pid)
    with pytest.raises(Refusal) as refused:  # the default is the own tree: a preview has its own stop
        running.Watcher(runner=Engines(), which=lambda name: None).stop_program(tmp_path, pid, when)
    assert refused.value.code == "running.not_here" and started[0].poll() is None
    with pytest.raises(Refusal):
        running.Watcher(runner=Engines(), which=lambda name: None).stop_program(tmp_path, os.getpid(), 0.0)


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_a_container_of_the_project_is_started_stopped_and_restarted(tmp_path: Path, action: str):
    ours = box("shop-db-1", labels={COMPOSE: str(tmp_path)})
    engines = Engines([ours])
    watch(engines).container_action(tmp_path, "docker", ours["id"], action)
    assert engines.asked[-1] == ["/usr/bin/docker", action, ours["id"]]  # no shell, no flag, nothing from outside


def test_a_container_of_another_project_is_never_touched(tmp_path: Path):
    theirs = box("other", labels={COMPOSE: str(tmp_path.parent / "other")})
    engines = Engines([theirs])
    with pytest.raises(Refusal) as refused:
        watch(engines).container_action(tmp_path, "docker", theirs["id"], "stop")
    assert refused.value.code == "running.not_here"
    assert not any(a[1] in ("start", "stop", "restart") for a in engines.asked)


@pytest.mark.parametrize("action", ["rm", "kill", "--force", "stop --time=0", "exec", "", "STOP"])
def test_only_start_stop_and_restart_reach_the_engine(tmp_path: Path, action: str):
    ours = box("shop-db-1", labels={COMPOSE: str(tmp_path)})
    engines = Engines([ours])
    with pytest.raises(Refusal) as refused:
        watch(engines).container_action(tmp_path, "docker", ours["id"], action)
    assert refused.value.code == "running.not_here" and not engines.asked


@pytest.mark.parametrize("name", ["--all", "../x", "abc", "a" * 64 + " --force", ""])
def test_an_action_on_a_name_that_is_no_container_id_never_reaches_the_engine(tmp_path: Path, name: str):
    engines = Engines([])
    with pytest.raises(Refusal) as refused:
        watch(engines).container_action(tmp_path, "docker", name, "stop")
    assert refused.value.code == "running.not_here" and not engines.asked


def test_an_engine_that_will_not_say_why_it_failed_says_what_it_said(tmp_path: Path):
    ours = box("shop-db-1", labels={COMPOSE: str(tmp_path)})
    engines = Engines([ours])
    engines.refuse_action = "Error response from daemon: driver failed programming external connectivity\nport is already allocated"
    with pytest.raises(Refusal) as refused:
        watch(engines).container_action(tmp_path, "docker", ours["id"], "start")
    assert refused.value.code == "running.action_failed"
    assert refused.value.params["detail"] == "Error response from daemon: driver failed programming external connectivity"


def test_stopping_and_starting_are_pressed_through_the_api(
    tmp_path: Path, started: list[subprocess.Popen], monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(running, "own_tree", lambda: {os.getpid()})
    engines = Engines()
    client, pid, project = make_client(tmp_path, watch(engines))
    here, _ = program(started, project)
    ours = box("shop-db-1", labels={COMPOSE: str(project)})
    engines.have["docker"] = [ours]
    base = f"/api/projects/{pid}/running"
    with client:
        found = client.get(base, headers=HEADERS).json()
        when = next(p["started"] for p in found["programs"] if p["pid"] == here)
        no_token = client.post(f"{base}/containers/docker/{ours['id']}/stop")
        assert no_token.status_code == 403 and not any(a[1] == "stop" for a in engines.asked)
        done = client.post(f"{base}/containers/docker/{ours['id']}/stop", headers=HEADERS)
        assert done.status_code == 200 and engines.asked[-1][1:] == ["stop", ours["id"]]
        refused = client.post(f"{base}/containers/docker/{ours['id']}/kill", headers=HEADERS)
        assert (refused.status_code, refused.json()["code"]) == (404, "running.not_here")
        wrong = client.post(f"{base}/programs/{here}/stop", headers=HEADERS, json={"started": when - 3600})
        assert (wrong.status_code, wrong.json()["code"]) == (404, "running.not_here") and started[0].poll() is None
        assert client.post(f"{base}/programs/{here}/stop", headers=HEADERS, json={}).status_code == 422
        stopped = client.post(f"{base}/programs/{here}/stop", headers=HEADERS, json={"started": when})
        assert stopped.status_code == 200
    started[0].wait(timeout=5)
    assert not psutil.pid_exists(here)


# -- an output explained by the model, on a press (decision 125) -------------------------------------------


def test_what_would_go_to_the_model_is_shown_first_with_the_secrets_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tomodel, "_gate", tomodel.Gate(tmp_path / "sent.jsonl"))
    model = Model()
    client, pid, _ = make_client(tmp_path, watch(Engines()), explainer=explainer(tmp_path, model, context=2048))
    log = "starting\nDB_PASSWORD=hunter2pw\n" + "".join(f"2026-12-17 line {n}\n" for n in range(5000))
    with client:
        found = client.post(f"/api/projects/{pid}/running/log/prepare", headers=HEADERS, json={"log": log}).json()
        assert found["cut"] is True and found["chars"] == len(found["text"]) and found["text"].endswith("line 4999\n")
        assert "hunter2pw" not in found["text"] and len(found["text"]) < len(log) // 2
        short = client.post(f"/api/projects/{pid}/running/log/prepare", headers=HEADERS, json={"log": "x\nDB_PASSWORD=hunter2pw\n"}).json()
        assert short == {"text": "x\nDB_PASSWORD=[hidden: password]\n", "hidden": {"password": 1}, "chars": 33, "cut": False}
        assert model.requests == [] and tomodel.current().entries() == []  # looking at it sends and notes nothing
        no_token = client.post(f"/api/projects/{pid}/running/log/prepare", json={"log": "x"})
        assert no_token.status_code == 403
        assert client.post("/api/projects/nothing/running/log/prepare", headers=HEADERS, json={"log": "x"}).status_code == 404
        too_big = client.post(f"/api/projects/{pid}/running/log/prepare", headers=HEADERS, json={"log": "x" * 200_001})
        assert too_big.status_code == 422


def test_an_output_is_explained_only_after_a_press_and_what_goes_is_noted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(tomodel, "_gate", tomodel.Gate(tmp_path / "sent.jsonl"))
    model = Model(said("The database is ready."))
    client, pid, _ = make_client(tmp_path, watch(Engines()), explainer=explainer(tmp_path, model))
    base = f"/api/projects/{pid}/running/log/explain"
    body = {"kind": "container", "id": "a" * 64, "name": "shop-db-1", "text": "ready\nDB_PASSWORD=hunter2pw\n", "language": "en"}
    with client:
        assert model.requests == []  # nothing went before the press
        assert client.post(base, json=body).status_code == 403
        made = client.post(base, headers=HEADERS, json=body).json()
        assert made["what"] == "log-container-" + "a" * 64 and made["status"] in ("waiting", "writing", "done")
        for _ in range(100):
            found = client.get(f"/api/projects/{pid}/explanations/{made['what']}", headers=HEADERS).json()["explanation"]
            if found["status"] == "done":
                break
            time.sleep(0.02)
        assert found["text"] == "The database is ready."
        assert "hunter2pw" not in model.asked() and "shop-db-1" in model.asked()  # hidden even if the window sent it as it was
        [entry] = tomodel.current().entries()
        assert (entry["purpose"], entry["hidden"]) == ("log", {"password": 1})
        for bad in ({**body, "id": "../x"}, {**body, "id": ""}, {**body, "kind": "program"}, {**body, "extra": 1}):
            assert client.post(base, headers=HEADERS, json=bad).status_code == 422, bad


def test_without_a_model_an_output_is_not_explained(tmp_path: Path):
    svc = Explainer(EventBus(), lambda: None, lambda: ("", 0), root=tmp_path)
    client, pid, _ = make_client(tmp_path, watch(Engines()), explainer=svc)
    body = {"kind": "container", "id": "a" * 64, "name": "c", "text": "x\n"}
    with client:
        answer = client.post(f"/api/projects/{pid}/running/log/explain", headers=HEADERS, json=body)
    assert (answer.status_code, answer.json()["code"]) == (409, "model.not_ready")
