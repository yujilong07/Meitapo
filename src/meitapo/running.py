"""What runs for a project (decision 118): the programs of the user's own that listen on a port from the
project's folder, and the containers that belong to it (docker and podman). Looking changes nothing; starting
and stopping is the user's press (decision 124): a container of the project's own list is started, stopped or
restarted by the engine, a program of that list is asked to end (SIGTERM, never a force), each after the list is read
again, so a number the user saw and the system has given to something else is never touched.

- A program is found by what it listens on (the system's table of sockets, which a user sees for their own
  programs), then by where it lives: its working folder, its executable, or a path in its command is inside the
  project. Its environment is never read (it holds passwords), and Meitapo's own processes are left out (a
  preview it started has its own list).
- A container belongs to the project when it was started by a compose file in the folder (its label) or mounts
  a folder of the project. The engine is asked in the fixed words of `_TEMPLATE`, which names the fields and
  leaves the environment out; no shell, never a word that came from outside. The output of a container is read
  only for a container the project's own list holds.
- What a command's containers came to is watched after it (`after_start`): those it started, and the services it asks
  about (`docker compose ps` leaves out the ones that ended; decisions 136, 139, 141 and 145). A command that was to run inside
  one that does not run is told so (`shut_out`, decision 144).
- Looking never raises: what cannot be read is said (an engine that does not answer is `down`), the rest is shown.
"""

from __future__ import annotations

import json
import math
import os
import re
import selectors
import shlex
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit

import psutil
from pydantic import BaseModel, ConfigDict, Field

from meitapo.agent import permissions
from meitapo.errors import Refusal
from meitapo.hardware.types import Note

ENGINES = ("docker", "podman")
PROGRAMS = (*ENGINES, "docker-compose", "podman-compose", "nerdctl")  # the commands that start containers
AFTER_START = 8.0  # seconds a container is watched once it started: one that cannot work dies in the first few
UNTIL_ANSWERS = 60.0  # seconds one that nothing answers in is watched on, while it goes on writing what it does
QUIET = 8.0  # seconds without a word from one that nothing answers in: it is not starting any more
HANG_UP = 0.5  # seconds: an engine's proxy drops a connection nobody in the container takes within milliseconds
LIST_TIMEOUT = 10.0  # seconds: an engine that is up answers at once; one that hangs is down
INSPECT_TIMEOUT = 20.0
LOG_TIMEOUT = 20.0
ACTION_TIMEOUT = 60.0  # the engine gives a container ten seconds to end before it is killed
ACTIONS = ("start", "stop", "restart")  # the words the engine is ever given for a container
GRACE = 5.0  # seconds a program has to end after it is asked
SAME_PROCESS = 1.0  # seconds: the start time the list showed and the system's now differ by less
MOST_CONTAINERS = 300  # looked at on one machine
COMMAND_LENGTH = 300  # characters of a program's command that are shown
DETAIL_LENGTH = 300
LOG_LINES = 400
LOG_LENGTH = 60_000
COMPOSE_FOLDER = "com.docker.compose.project.working_dir"  # set by docker compose, and by podman-compose
COMPOSE_SERVICE = "com.docker.compose.service"
COMPOSE_FILES = "com.docker.compose.project.config_files"  # joined by commas
COMPOSE_ONCE = "com.docker.compose.oneoff"  # "True" for a container of `compose run`
COMPOSE_LENGTH = 1_000_000  # of a compose file that is read for the names of its services
# What asks about the containers, or is to bring them up, after `docker`, `docker container` and `docker compose`.
_ASKING = {"": ("ps",), "container": ("ls", "list", "ps"), "compose": ("ps", "up")}
_ENTERING = dict.fromkeys(_ASKING, ("exec",))  # what runs a command inside a container that is there
_KEPT = ("-e", "--env", "-u", "--user", "-w", "--workdir")  # its options that `run` has too, each with a value
_VALUED = (*_KEPT, "--env-file", "--index", "--detach-keys")
_STARTS_NONE = permissions.WIDE | {"cd", "sleep"}  # beside a look in one line
LOOPBACK = ("127.0.0.1", "::1", "localhost")
EVERY_ADDRESS = ("", "0.0.0.0", "::")

# The fields of a container that are read, and nothing else: its environment holds secrets. The state is taken
# whole, since a container with no health check has no `Health` to name (the engine fails a template that does).
_TEMPLATE = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Config.Image}},"state":{{json .State}},'
    '"labels":{{json .Config.Labels}},"mounts":{{json .Mounts}},"ports":{{json .NetworkSettings.Ports}},'
    '"label":{{json .ProcessLabel}},"ran":[{{json .Path}},{{json .Args}}]}'
)
_USERS_OWN = re.compile(r"_home(?:_dir)?_t$|^user_tmp_t$")  # labels no confined container reads
_ID = re.compile(r"[0-9a-f]{64}")
_SHUT = re.compile(r"is not running|is restarting, wait|no such container|container state improper", re.IGNORECASE)  # docker, podman
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_TIME = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-]\d\d:\d\d)$")


class Listen(BaseModel):
    """A port something listens on, and the address that reaches it from this computer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    port: int
    url: str
    public: bool  # open to the network, not only to this computer


class Program(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pid: int
    name: str
    command: str
    folder: str  # where it lives in the project: "." or "web"
    listens: tuple[Listen, ...]
    started: float  # seconds since 1970


class Container(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    engine: Literal["docker", "podman"]
    id: str
    name: str
    image: str
    service: str  # its name in the compose file; "" when it has none
    state: str  # running, exited, paused, restarting, created, ...
    running: bool
    health: str  # "", healthy, unhealthy, starting
    listens: tuple[Listen, ...]
    started: float  # 0 when it never ran
    ended: float = 0.0  # 0 when it has not ended since it was made
    exit_code: int = 0  # of one that does not run
    error: str = ""  # why the engine could not start it, as the engine says it
    kept_out: tuple[str, ...] = ()  # where in it folders are mounted that SELinux keeps it from reading
    ran: tuple[str, ...] = Field(default=(), exclude=True)  # its program and arguments; not for the window, a password may be there
    says: str = Field(default="", exclude=True)  # what its health check said when it last failed; not for the window either


class Asks(BaseModel):
    """What a command says of the project's services: `docker compose ps` asks how they are, `up` is to bring them up."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    up: bool
    only: bool  # the line does nothing else: what it shows was there before it
    file: bool  # it asks compose, which fails where there is no compose file
    words: tuple[str, ...] = ()  # after `ps` or `up`: its options, and the services it names, if any
    compose: str  # what compose is called with here: `docker compose -f dev.yml`


class Enters(BaseModel):
    """A command that a line is to run inside a container that is there: `docker compose exec web ls`."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str  # what the line calls the container: compose wants the service's name, the engine the container's
    compose: str  # what compose is called with (`docker compose -f dev.yml`); "" when the engine itself is asked
    options: tuple[str, ...] = ()  # those that `run` has too: `-e A=1`
    words: tuple[str, ...] = ()  # the command; none, and no options, when the app cannot read the whole line


class Started(BaseModel):
    """The containers a command started or asks about, some seconds later."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    up: tuple[Container, ...] = ()
    finished: tuple[Container, ...] = ()  # ended by themselves with 0: a job that did its work
    # Ended with an error, start again and again, or were never started; with their output.
    fell: tuple[tuple[Container, str], ...] = ()
    silent: tuple[tuple[Container, str], ...] = ()  # run, but nothing answers on any port they publish; with their output
    unwell: tuple[tuple[Container, str], ...] = ()  # run, but their health check fails; with what it said last
    last: dict[str, float] = {}  # of those that do not work, by id: when each ended, wrote its last line, or (unwell) was started
    started: tuple[str, ...] = ()  # the ids of those the command started; the others it only asks about
    none: bool = False  # no service of a compose file here has a container, at work or not
    watched: float = AFTER_START  # seconds they were looked at

    @property
    def failed(self) -> bool:
        """Something does not work. One that runs and wrote nothing may be there to work in (`sleep infinity`)."""
        return bool(self.fell or self.unwell) or any(log.strip() for _, log in self.silent)


class Engine(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: Literal["docker", "podman"]
    state: Literal["ok", "down"]
    detail: str = ""  # what it said when it is down


class Running(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    programs: tuple[Program, ...] = ()
    containers: tuple[Container, ...] = ()
    engines: tuple[Engine, ...] = ()  # the ones that are installed
    notes: tuple[Note, ...] = ()


class Runner(Protocol):
    def __call__(self, argv: list[str], timeout: float, merge: bool = False) -> subprocess.CompletedProcess[str]: ...


def run(argv: list[str], timeout: float, merge: bool = False) -> subprocess.CompletedProcess[str]:
    """Runs a program without a shell and without a terminal. Raises OSError or subprocess.TimeoutExpired.
    `merge`: its error output comes in the same text, in the order it was written (a container's log)."""
    return subprocess.run(
        argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT if merge else subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", timeout=timeout, check=False,
        env={**os.environ, "LC_ALL": "C"}, start_new_session=os.name == "posix",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )  # fmt: skip


# -- programs ------------------------------------------------------------------------------------------


def own_tree() -> set[int]:
    """Meitapo and everything it started: its previews, trial runs and model server."""
    found = {os.getpid()}
    try:
        found |= {child.pid for child in psutil.Process().children(recursive=True)}
    except psutil.Error:
        pass
    return found


def _within(path: str, root: str) -> bool:
    real = os.path.realpath(path)
    return real == root or real.startswith(root + os.sep)


def _where(root: str, cwd: str, exe: str, args: list[str]) -> str | None:
    """Where in the project a program lives, or None when it is not the project's: its working folder, its
    executable (a project's own virtualenv), or an absolute path in its command."""
    places = [cwd, exe]
    for arg in args:
        places += [part for part in (arg, arg.partition("=")[2]) if part and os.path.isabs(part)]
    for place in places:
        if not place or not os.path.isabs(place) or not _within(place, root):
            continue
        real = os.path.realpath(place)
        folder = real if os.path.isdir(real) else os.path.dirname(real)
        return os.path.relpath(folder, root) if folder != root else "."
    return None


def _short(arg: str, roots: tuple[str, ...], home: str) -> str:
    """A path of the project as it is read from the project's folder, and one of the user's home as `~`."""
    for bases, mark in ((roots, ""), ((home,), "~")):
        for base in bases:
            if arg == base:
                return mark or "."
            if base and arg.startswith(base + os.sep):
                return (mark + os.sep if mark else "") + arg[len(base) + 1 :]
    return arg


def _address(host: str) -> tuple[str, bool]:
    """The address that reaches a listener from this computer, and whether the network reaches it too."""
    if host in LOOPBACK:
        return ("[::1]" if host == "::1" else "127.0.0.1"), False
    if host in EVERY_ADDRESS or host == "::ffff:0.0.0.0":
        return "127.0.0.1", True
    return (f"[{host}]" if ":" in host else host), True


def _listen(host: str, port: int) -> Listen:
    shown, public = _address(host)
    return Listen(port=port, url=f"http://{shown}:{port}", public=public)


def _merged(found: list[Listen]) -> tuple[Listen, ...]:
    """One entry for a port that is open on both IPv4 and IPv6; open to the network if either is."""
    by_port: dict[int, Listen] = {}
    for one in found:
        seen = by_port.get(one.port)
        if seen is None or (one.public and not seen.public):
            by_port[one.port] = one
    return tuple(sorted(by_port.values(), key=lambda one: one.port))


def programs(folder: Path, skip: Collection[int] = ()) -> tuple[tuple[Program, ...], Note | None]:
    """The programs listening on a port that live in the folder, not counting the processes in `skip`."""
    root = os.path.realpath(folder)
    roots, home = (root, os.path.abspath(folder)), os.path.expanduser("~")
    try:
        table = psutil.net_connections("inet")
    except (psutil.Error, OSError):
        return (), Note(code="running.no_programs", message="The system would not list what listens on a port")
    listening: dict[int, list[Listen]] = {}
    for one in table:
        if one.status == psutil.CONN_LISTEN and one.pid is not None and one.pid not in skip and one.laddr:
            listening.setdefault(one.pid, []).append(_listen(str(one.laddr.ip), int(one.laddr.port)))
    found: list[Program] = []
    for pid, listens in listening.items():
        try:
            process = psutil.Process(pid)
            with process.oneshot():
                args, name, started = process.cmdline(), process.name(), process.create_time()
                where = _where(root, process.cwd(), process.exe(), args)
        except (psutil.Error, OSError):
            continue  # another user's, or gone since the table was read
        if where is None:
            continue
        command = shlex.join(_short(arg, roots, home) for arg in args) if args else name
        if len(command) > COMMAND_LENGTH:
            command = command[: COMMAND_LENGTH - 1] + "…"
        found.append(Program(pid=pid, name=name, command=command, folder=where, listens=_merged(listens), started=started))
    return tuple(sorted(found, key=lambda p: (p.folder, p.listens[0].port))), None


# -- containers ----------------------------------------------------------------------------------------


def _epoch(text: object) -> float:
    """An engine's time (`2026-12-17T10:00:00.123456789Z`) in seconds since 1970; 0 for the one that means never."""
    match = _TIME.match(text) if isinstance(text, str) else None
    if match is None:
        return 0.0
    moment, fraction, zone = match.groups()
    try:
        when = datetime.fromisoformat(f"{moment}.{(fraction or '0')[:6].ljust(6, '0')}{'+00:00' if zone == 'Z' else zone}")
    except ValueError:
        return 0.0
    return max(when.astimezone(UTC).timestamp(), 0.0)


def _published(ports: object) -> tuple[Listen, ...]:
    found: list[Listen] = []
    if not isinstance(ports, dict):
        return ()
    for key, bindings in ports.items():
        if not str(key).endswith("/tcp") or not isinstance(bindings, list):
            continue
        for binding in bindings:
            number = str(binding.get("HostPort") or "") if isinstance(binding, dict) else ""
            if number.isdigit() and 0 < int(number) < 65536:
                found.append(_listen(str(binding.get("HostIp") or ""), int(number)))
    return _merged(found)


def _belongs(raw: dict, root: str) -> bool:
    labels = raw.get("labels")
    folder = labels.get(COMPOSE_FOLDER) if isinstance(labels, dict) else None
    if isinstance(folder, str) and folder and _within(folder, root):
        return True
    mounts = raw.get("mounts")
    return isinstance(mounts, list) and any(
        isinstance(m, dict) and m.get("Type") == "bind" and isinstance(m.get("Source"), str) and m["Source"]
        and _within(m["Source"], root)
        for m in mounts
    )  # fmt: skip


def asks(command: str) -> Asks | None:
    """What a line asks about the project's services or is to bring up; None when it does neither. Of several the last
    says which services."""
    line = [(words, _asked(words)) for words in permissions.pieces(command)]
    found = [one for _, one in line if one is not None]
    only = all((one and not one.up) or permissions.program(words[0]) in _STARTS_NONE for words, one in line)
    return found[-1].model_copy(update={"up": any(one.up for one in found), "only": only}) if found else None


def _asked(words: list[str]) -> Asks | None:
    group, at = _subcommand(words, _ASKING)
    if not at:
        return None
    up, file = words[at] == "up", group == "compose"
    compose = shlex.join(words[:at] if file else [words[0], "compose"])
    return Asks(up=up, only=not up, file=file, words=tuple(words[at + 1 :]), compose=compose)


def enters(command: str) -> tuple[Enters, ...]:
    """The commands a line is to run inside containers that are there."""
    found, read = [], permissions.commands_in(command) is not None
    for words in permissions.pieces(command):
        group, at = _subcommand(words, _ENTERING)
        if not at:
            continue
        compose, options = shlex.join(words[:at]) if group == "compose" else "", []
        at += 1
        while at < len(words) and words[at].startswith("-"):
            option = words[at : at + (2 if words[at] in _VALUED else 1)]
            options += option if option[0].partition("=")[0] in _KEPT else []
            at += len(option)
        if at < len(words):
            rest = {"options": tuple(options), "words": tuple(words[at + 1 :])} if read else {}
            found.append(Enters(name=words[at], compose=compose, **rest))
    return tuple(found)


def _subcommand(words: list[str], wanted: Mapping[str, tuple[str, ...]]) -> tuple[str, int]:
    """Where in `docker …` one of the subcommands that are looked for stands, 0 when it is another command; and its group:
    `compose`, `container`, or "" for the engine's own. `wanted`: the subcommands by group."""
    name, group, at = permissions.program(words[0]), "", 1
    if name not in PROGRAMS:
        return "", 0
    if name.endswith("-compose"):
        group = "compose"
    while at < len(words):
        word = words[at]
        if word in wanted[group]:
            return group, at
        if not group and word in wanted:
            group, at = word, at + 1
        elif word.startswith("-"):  # an option, and its value (`-f dev.yml`) unless that is the word looked for
            value = "=" not in word and at + 1 < len(words) and words[at + 1] not in (*wanted, *wanted[group])
            at += 2 if value else 1
        else:
            break
    return "", 0


def _is_service(raw: dict, where: str) -> bool:
    """Whether a container is a service of a compose file that counts in the folder `where` (there, above it or below
    it), as the file is now: not one made by `compose run`, nor one left of a service the file has no more. The folders
    below the user's home are many projects, so the home itself has only its own."""
    found = raw.get("labels")
    labels = found if isinstance(found, dict) else {}
    folder, service = str(labels.get(COMPOSE_FOLDER) or ""), str(labels.get(COMPOSE_SERVICE) or "")
    if not folder or not service or str(labels.get(COMPOSE_ONCE)).lower() == "true":
        return False
    folder, home = os.path.realpath(folder), os.path.expanduser("~")
    if not _within(where, folder) and (not _within(folder, where) or _within(home, where)):
        return False
    files = [os.path.join(folder, name) for name in str(labels.get(COMPOSE_FILES) or "").split(",") if name]
    return not files or any(_names_service(path, service) for path in files)


def _names_service(path: str, service: str) -> bool:
    """Whether a compose file has a key of this name (comments aside). True when it cannot be told: the file is not
    there, or it includes others."""
    try:
        if not os.path.isfile(path):
            return True
        with open(path, encoding="utf-8", errors="replace") as file:
            text = file.read(COMPOSE_LENGTH)
    except OSError:
        return True
    text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    key = rf"""(?<![\w.-])["']?{re.escape(service)}["']?\s*:(?=[\s{{]|$)"""
    return re.search(rf"^include\s*:|{key}", text, re.MULTILINE) is not None


def _enforcing() -> bool:
    try:
        return Path("/sys/fs/selinux/enforce").read_text().strip() == "1"
    except OSError:
        return False


def _label(path: str) -> str:
    """The type SELinux gave a folder (`user_home_t`), "" when it has none or the system does not tell."""
    try:
        parts = os.getxattr(path, "security.selinux").decode(errors="replace").strip("\0").split(":")
    except (OSError, AttributeError):  # no SELinux, or no such call on this system
        return ""
    return parts[2] if len(parts) > 2 else ""


def _kept_out(raw: dict) -> tuple[str, ...]:
    """Where the container has folders of the user's that SELinux keeps it from reading: the container is confined, and
    the folder has a label of the user's home. Mounted with `z` it gets a label that containers read."""
    confined = str(raw.get("label") or "").split(":")
    mounts = raw.get("mounts")
    if len(confined) < 3 or confined[2] != "container_t" or not isinstance(mounts, list) or not _enforcing():
        return ()
    return tuple(
        str(m.get("Destination") or "") for m in mounts
        if isinstance(m, dict) and m.get("Type") == "bind" and _USERS_OWN.search(_label(str(m.get("Source") or "")))
    )  # fmt: skip


def _ran(raw: dict) -> tuple[str, ...]:
    """The program a container runs and its arguments: the image's entrypoint, and what the compose file or the image says."""
    said = raw.get("ran")
    program, arguments = said if isinstance(said, list) and len(said) == 2 else ("", None)
    return tuple(str(word) for word in (program, *(arguments if isinstance(arguments, list) else ())) if word)


def _says(health: object) -> str:
    """What a container's health check said when it last failed."""
    log = health.get("Log") if isinstance(health, dict) else None
    failed = [one for one in log if isinstance(one, dict) and one.get("ExitCode")] if isinstance(log, list) else []
    return _ANSI.sub("", str(failed[-1].get("Output") or "")) if failed else ""


def _container(engine: Literal["docker", "podman"], raw: dict) -> Container | None:
    identity, name = raw.get("id"), raw.get("name")
    if not isinstance(identity, str) or not _ID.fullmatch(identity) or not isinstance(name, str):
        return None
    found = raw.get("labels")
    labels: dict = found if isinstance(found, dict) else {}
    said = raw.get("state")
    said = said if isinstance(said, dict) else {}
    state = str(said.get("Status") or "")
    health = said.get("Health")
    return Container(
        engine=engine, id=identity, name=name.lstrip("/"), image=str(raw.get("image") or ""),
        service=str(labels.get(COMPOSE_SERVICE) or ""), state=state, running=state in ("running", "restarting"),
        health=str(health.get("Status") or "") if isinstance(health, dict) else "",
        listens=_published(raw.get("ports")), started=_epoch(said.get("StartedAt")), ended=_epoch(said.get("FinishedAt")),
        exit_code=said["ExitCode"] if isinstance(said.get("ExitCode"), int) else 0,
        error=str(said.get("Error") or "")[:DETAIL_LENGTH], kept_out=_kept_out(raw), ran=_ran(raw), says=_says(health),
    )  # fmt: skip


def _nobody_answers(listens: tuple[Listen, ...]) -> bool:
    """Whether each of the ports refuses a connection or drops it at once: nothing listens behind it. The connection is
    opened and nothing is sent. False when there is no port, and when it is not known (no answer in time)."""
    waiting, refused = selectors.DefaultSelector(), 0
    try:
        for one in listens:
            place = urlsplit(one.url)
            try:
                waiting.register(socket.create_connection((place.hostname or "", one.port), HANG_UP), selectors.EVENT_READ)
            except (ConnectionRefusedError, ConnectionResetError):
                refused += 1
            except OSError:
                return False
        deadline = time.monotonic() + HANG_UP
        while waiting.get_map() and (left := deadline - time.monotonic()) > 0:
            for key, _ in waiting.select(left):
                link = key.fileobj
                assert isinstance(link, socket.socket)
                try:
                    if link.recv(1):
                        return False  # it spoke first, as a mail server or MySQL does
                except ConnectionResetError:
                    pass
                except OSError:
                    return False
                refused += 1
                waiting.unregister(link)
                link.close()
        return 0 < len(listens) == refused
    finally:
        for key in list(waiting.get_map().values()):
            key.fileobj.close()  # type: ignore[union-attr]
        waiting.close()


def _first_line(text: str) -> str:
    line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return line[:DETAIL_LENGTH]


class Watcher:
    """Looks at what runs for a project. `runner` and `which` are the seams the tests use: no engine is needed."""

    def __init__(
        self, runner: Runner = run, which: Callable[[str], str | None] = shutil.which, grace: float = GRACE
    ) -> None:
        self._run = runner
        self._which = which
        self._grace = grace

    def look(self, folder: Path, skip: Collection[int] | None = None) -> Running:
        root = os.path.realpath(folder)
        found, note = programs(folder, own_tree() if skip is None else skip)
        containers: list[Container] = []
        engines: list[Engine] = []
        for name in ENGINES:
            binary = self._which(name)
            if binary is None:
                continue
            ours, engine = self._ask(name, binary, root)  # type: ignore[arg-type]
            containers += ours
            engines.append(engine)
        return Running(programs=found, containers=tuple(containers), engines=tuple(engines), notes=(note,) if note else ())

    def _ask(self, name: Literal["docker", "podman"], binary: str, root: str) -> tuple[list[Container], Engine]:
        """The containers of an engine that belong to the project."""
        found, engine = self._inspect(name, binary)
        return [one for raw in found if _belongs(raw, root) and (one := _container(name, raw)) is not None], engine

    def _inspect(self, name: Literal["docker", "podman"], binary: str) -> tuple[list[dict], Engine]:
        """Every container of an engine, as `_TEMPLATE` gives it."""
        try:
            listed = self._run([binary, "ps", "-aq", "--no-trunc"], LIST_TIMEOUT)
            if listed.returncode != 0:
                return [], Engine(name=name, state="down", detail=_first_line(listed.stderr))
            ids = [line for line in listed.stdout.split() if _ID.fullmatch(line)][:MOST_CONTAINERS]
            if not ids:
                return [], Engine(name=name, state="ok")
            argv = [binary, "container", "inspect", "--format", _TEMPLATE, *ids]
            inspected = self._run(argv, INSPECT_TIMEOUT)
        except subprocess.TimeoutExpired:
            return [], Engine(name=name, state="down", detail="did not answer")
        except OSError as exc:
            return [], Engine(name=name, state="down", detail=str(exc)[:DETAIL_LENGTH])
        if inspected.returncode != 0 and not inspected.stdout.strip():
            return [], Engine(name=name, state="down", detail=_first_line(inspected.stderr))
        found: list[dict] = []
        for line in inspected.stdout.splitlines():
            try:
                raw = json.loads(line)
            except ValueError:
                continue
            if isinstance(raw, dict):
                found.append(raw)
        return found, Engine(name=name, state="ok")

    def after_start(
        self, folder: Path, since: float, wait: float | None = None, step: float = 1.0, asks: Asks | None = None,
        cwd: Path | None = None,
    ) -> Started:  # fmt: skip
        """What became of the folder's containers started after `since` (seconds since 1970), once they were watched for
        `wait` seconds (less when none runs any more). One that runs and answers on none of its ports is watched on while
        it goes on writing: it may be starting. With `asks`, also of the services the command asks about or is to bring
        up, of the compose files that count in `cwd`; one that ran before is watched until it has run for as long.
        Never raises: an engine that does not answer has none."""
        wait, began = AFTER_START if wait is None else wait, time.monotonic()
        if asks is not None and asks.only:
            since = math.inf  # one that starts meanwhile is started by its restart policy
        root, where = os.path.realpath(folder), os.path.realpath(cwd or folder)
        first: dict[str, float] = {}  # when each was first seen to have started: later again, it was restarted
        again: set[str] = set()

        def age(c: Container) -> float:
            return time.monotonic() - began if c.started >= since else time.time() - c.started

        while True:
            mine, some = self._meant(root, where, since, asks)
            again |= {
                c.id for c in mine
                if c.state == "restarting" or (c.started and first.setdefault(c.id, c.started) != c.started)
            }  # fmt: skip
            steady = [c for c in mine if c.running and c.id not in again]
            young = any(age(c) < wait for c in steady)
            shut = [] if young else [c for c in steady if _nobody_answers(c.listens)]
            last = {c.id: self._last_word(c) for c in shut}
            starting = any(age(c) < wait + UNTIL_ANSWERS and time.time() - last[c.id] < QUIET for c in shut)
            watched = time.monotonic() - began
            if not (young or starting) or watched >= wait + UNTIL_ANSWERS:
                break
            time.sleep(step)
        fell = [c for c in mine if c.id in again or (not c.running and (c.exit_code != 0 or not c.started))]
        unwell = [c for c in steady if c.health == "unhealthy" and c not in shut]
        left = [c for c in mine if c not in fell and c not in shut and c not in unwell]
        if not mine:
            return Started(none=asks is not None and asks.file and not some)
        return Started(
            up=tuple(c for c in left if c.running or c.state == "paused"),
            finished=tuple(c for c in left if c.state in ("exited", "stopped")),
            fell=tuple((c, self._end_of(folder, c)) for c in fell), silent=tuple((c, self._end_of(folder, c)) for c in shut),
            unwell=tuple((c, c.says) for c in unwell), started=tuple(c.id for c in mine if c.started >= since), watched=watched,
            last=last | {c.id: c.ended for c in fell} | {c.id: c.started for c in unwell},
        )  # fmt: skip

    def _meant(self, root: str, where: str, since: float, asks: Asks | None) -> tuple[list[Container], bool]:
        """The project's containers a command is about: those started since, and the services it asks about (the ones it
        names, all when it names none). And whether any service here has a container, for all the engines say."""
        found: dict[str, tuple[Container, bool]] = {}  # by id: `docker` may be podman by another name
        some = False
        for name in ENGINES:
            if (path := self._which(name)) is None:
                continue
            boxes, engine = self._inspect(name, path)  # type: ignore[arg-type]
            some = some or engine.state != "ok"
            for raw in boxes:
                asked = asks is not None and _is_service(raw, where)
                some = some or asked
                if _belongs(raw, root) and (one := _container(name, raw)) is not None:  # type: ignore[arg-type]
                    found[one.id] = one, asked
        named = {c.service for c, asked in found.values() if asked} & set(asks.words if asks else ())
        mine = [c for c, asked in found.values() if c.started >= since or (asked and (not named or c.service in named))]
        return mine, some

    def shut_out(
        self, folder: Path, cwd: Path, since: float, line: Collection[Enters], output: str
    ) -> tuple[Enters, Container] | None:
        """The first command of a line that did not get into a container of the project, and that container. It did not
        run when the line began (`since`), or the engine says in the line's `output` that nothing went in; or it was called
        by its own name where compose wants the service's, or by the service's where the engine wants its own. One that is
        no service of the compose files that count in `cwd` has no `service` here. Never raises: None when no engine
        answers."""
        root, where = os.path.realpath(folder), os.path.realpath(cwd)
        boxes: dict[str, Container] = {}  # by id: `docker` may be podman by another name
        for name in ENGINES:
            if (path := self._which(name)) is None:
                continue
            for raw in self._inspect(name, path)[0]:  # type: ignore[arg-type]
                if _belongs(raw, root) and (one := _container(name, raw)) is not None:  # type: ignore[arg-type]
                    boxes[one.id] = one if _is_service(raw, where) else one.model_copy(update={"service": ""})
        for asked in line:
            called = [c for c in boxes.values() if c.name == asked.name or (len(asked.name) > 5 and c.id.startswith(asked.name))]
            services = [c for c in boxes.values() if c.service == asked.name]
            known, others = (services, called) if asked.compose else (called, services)
            if any(c.state in ("running", "paused") for c in known):
                continue  # it went in
            if known and (known[0].ended < since or _SHUT.search(output)):
                return asked, known[0]
            if others and not known:
                return asked, next((c for c in others if c.state == "running"), others[0])
        return None

    def _last_word(self, container: Container) -> float:
        """When a container last wrote a line (seconds since 1970), or started if it wrote none or this is not known."""
        binary = self._which(container.engine)
        try:
            done = self._run([binary or "", "logs", "--timestamps", "--tail", "1", container.id], LOG_TIMEOUT, True)
        except (OSError, subprocess.SubprocessError):
            return container.started
        words = done.stdout.split(None, 1) if done.returncode == 0 else []
        return max(_epoch(words[0]) if words else 0.0, container.started)

    def _end_of(self, folder: Path, container: Container) -> str:
        try:
            return self.log(folder, container.engine, container.id)
        except Refusal:
            return ""  # gone since

    def log(self, folder: Path, engine: str, container_id: str) -> str:
        """The end of a container's output, for a container the project's own list holds. A Refusal otherwise."""
        binary = self._which(engine) if engine in ENGINES else None
        if binary is None or not _ID.fullmatch(container_id):
            raise Refusal("no such container here", "running.not_here")
        ours, _ = self._ask(engine, binary, os.path.realpath(folder))  # type: ignore[arg-type]
        if container_id not in {c.id for c in ours}:
            raise Refusal("no such container here", "running.not_here")
        try:
            done = self._run([binary, "logs", "--tail", str(LOG_LINES), container_id], LOG_TIMEOUT, True)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refusal("the engine would not give the output", "running.log_failed", detail=str(exc)[:DETAIL_LENGTH]) from exc
        if done.returncode != 0:
            raise Refusal("the engine would not give the output", "running.log_failed", detail=_first_line(done.stdout))
        text = "".join(_ANSI.sub("", done.stdout).splitlines(keepends=True)[-LOG_LINES:])
        if len(text) > LOG_LENGTH:
            text = text[-LOG_LENGTH:].partition("\n")[2]  # from a whole line
        return text

    def container_action(self, folder: Path, engine: str, container_id: str, action: str) -> None:
        """Start, stop or restart a container the project's own list holds, as the engine does it. A Refusal when
        it is not there, and when the engine will not."""
        binary = self._which(engine) if engine in ENGINES else None
        if binary is None or action not in ACTIONS or not _ID.fullmatch(container_id):
            raise Refusal("no such container here", "running.not_here")
        ours, _ = self._ask(engine, binary, os.path.realpath(folder))  # type: ignore[arg-type]
        if container_id not in {c.id for c in ours}:
            raise Refusal("no such container here", "running.not_here")
        try:
            done = self._run([binary, action, container_id], ACTION_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refusal("the engine did not do it", "running.action_failed", detail=str(exc)[:DETAIL_LENGTH] or "did not answer") from exc
        if done.returncode != 0:
            raise Refusal("the engine did not do it", "running.action_failed", detail=_first_line(done.stderr or done.stdout))

    def stop_program(self, folder: Path, pid: int, started: float, skip: Collection[int] | None = None) -> None:
        """Ask a program of the project's own list to end (SIGTERM; on Windows the system's terminate). It is the
        program the user saw when `pid` is in the list read now with the same start time: a number that the system
        gave to another process since is not touched. A program that does not end is said so, and left."""
        found, _ = programs(folder, own_tree() if skip is None else skip)
        shown = next((p for p in found if p.pid == pid and abs(p.started - started) < SAME_PROCESS), None)
        if shown is None:
            raise Refusal("no such program here", "running.not_here")
        try:
            process = psutil.Process(pid)
            if abs(process.create_time() - shown.started) >= SAME_PROCESS:
                raise Refusal("no such program here", "running.not_here")
            process.terminate()
            process.wait(self._grace)
        except psutil.NoSuchProcess:
            return  # it ended by itself in the meantime: what was asked is so
        except psutil.TimeoutExpired as exc:
            raise Refusal("the program did not end", "running.would_not_stop") from exc
        except psutil.AccessDenied as exc:
            raise Refusal("the system does not let this program be stopped", "running.not_allowed") from exc
