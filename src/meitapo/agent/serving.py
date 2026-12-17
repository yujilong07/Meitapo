"""Running a program the way its user would, and finding where it serves: the pieces a trial run
(agent/trial.py) and a preview (app/preview.py, decision 101) share.

A command is started in its own session (so everything it starts can be stopped with it), its output is
collected on a thread, and a server is found by the address it prints, the port named in $PORT, or a port
it opens among the common ones. A port that something listened on before the program started is never taken
for the program's (a program that printed "port 8000" and failed to bind it, or named another service's
address, would have its neighbour tested or shown instead).
"""

from __future__ import annotations

import os
import re
import shlex
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

import psutil

from meitapo.agent import sandbox
from meitapo.engines.server import spawn_bound

COMMON_PORTS = (8000, 5000, 3000, 8080, 8501, 4200, 5173, 4000, 8888)
# The address a server prints, or "port 8000" in its words.
_ANNOUNCED = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\])(?::(\d{2,5}))|\bport\D{1,3}(\d{2,5})\b", re.I)


def start(
    command: str, cwd: Path, env: dict[str, str], confinement: sandbox.Confinement | None = None, *,
    bound: bool = False, tool_bin: Path | None = None,
) -> subprocess.Popen:  # fmt: skip
    """Starts `command` in `cwd` (inside the sandbox when there is a confinement). `bound`: it lives as long as
    Meitapo and ends with it (a preview), instead of as long as the thread that started it (a trial run).
    `tool_bin`: the project's own executables folder (node_modules/.bin, .venv/bin), first on PATH. It is put
    there by the command itself: the login shell the command runs in may set PATH again (Debian's /etc/profile
    does), and what the environment said would be lost."""
    posix = os.name == "posix"
    if tool_bin is not None and posix:
        command = f'export PATH={shlex.quote(str(tool_bin))}":$PATH"; {command}'
    line: list[str] | str = ["bash", "-lc", command] if posix else command
    if confinement is not None:
        line = sandbox.argv(confinement, command, cwd)
    popen = spawn_bound if bound else subprocess.Popen
    return popen(
        line,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=posix,
        shell=not posix,
    )


def stop(process: subprocess.Popen) -> None:
    """Stop the program and everything it started (a reloader, worker processes)."""
    if process.poll() is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGTERM)
        else:
            process.terminate()
        process.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            if os.name == "posix":
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
            process.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass


class Output:
    """Collects the program's output on a thread while the trial goes on."""

    def __init__(self, process: subprocess.Popen) -> None:
        self._lines: list[str] = []
        self._lock = threading.Lock()
        self._thread = threading.Thread(target=self._read, args=(process,), daemon=True)
        self._thread.start()

    def _read(self, process: subprocess.Popen) -> None:
        assert process.stdout is not None
        for raw in process.stdout:
            with self._lock:
                self._lines.append(raw.decode(errors="replace").rstrip("\n"))
                if len(self._lines) > 4000:
                    del self._lines[:1000]

    def text(self) -> str:
        with self._lock:
            return "\n".join(self._lines)

    def join(self) -> None:
        self._thread.join(timeout=3)


class Work:
    """Whether a program is at work or only waits (for input, a request, a file to change). One that is at work
    prints, or uses the processor: itself or anything it started."""

    SHARE = 0.2  # of one core; a watcher that looks around a few times a second uses less

    def __init__(self, process: subprocess.Popen, output: Output) -> None:
        self._process, self._output = process, output
        self._said, self._used, self._at = output.text(), self._processor(), time.monotonic()

    def went_on(self) -> bool:
        """It was at work at some time since this object was made."""
        used, took = self._processor() - self._used, time.monotonic() - self._at
        return self._output.text() != self._said or used >= self.SHARE * took

    def _processor(self) -> float:
        """Seconds of the processor the program, what it started and what of that has ended have used."""
        total = 0.0
        try:
            root = psutil.Process(self._process.pid)
            family = [root, *root.children(recursive=True)]
        except psutil.Error:
            return total
        for one in family:
            try:
                times = one.cpu_times()
            except psutil.Error:
                continue
            total += times.user + times.system + getattr(times, "children_user", 0.0) + getattr(times, "children_system", 0.0)
        return total


def names_address(text: str) -> bool:
    """The output names an address on this computer, as a server does when it starts."""
    return re.search(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]):\d{2,5}", text) is not None


# What a server prints when it starts: a word of starting and, after it on the line, where it listens.
_ANNOUNCES = re.compile(
    r"(?:running|listening|serving|started|local)\b[^\n]{0,60}?(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]):\d{2,5}",
    re.IGNORECASE,
)


def announced_port(text: str) -> int | None:
    """The port a server said it listens on ("Uvicorn running on http://0.0.0.0:8000"), or None."""
    match = _ANNOUNCES.search(text)
    port = re.search(r":(\d{2,5})\b", match.group(0)) if match else None
    return int(port.group(1)) if port else None


def announces_server(text: str) -> bool:
    """The output says a server started and where it listens ("Uvicorn running on http://127.0.0.1:8000"), not that it
    merely names an address (a request in a test's log, a link in a message)."""
    return _ANNOUNCES.search(text) is not None


def wait_for_server(
    process: subprocess.Popen, output: Output, port: int, busy_before: set[int], wait: float
) -> tuple[str, int] | None:
    """(host, port) once the program serves: on a port it printed, on $PORT, or on a
    common port. A port something listened on before it started is never taken for it
    (a program that printed "port 8000" and failed to bind it, or named another service's
    address, would have the trial test that other program). None if it exits or time
    runs out."""
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return None
        announced = [int(a or b) for a, b in _ANNOUNCED.findall(output.text())]
        for candidate in (p for p in [*announced, port, *COMMON_PORTS] if p not in busy_before):
            host = host_of(candidate)
            if host:
                return host, candidate
        time.sleep(0.25)
    return None


LOOPBACK_OR_ANY = {"127.0.0.1", "::1", "0.0.0.0", "::", "::ffff:127.0.0.1"}


def busy_ports() -> set[int]:
    """The ports something listens on now where the trial probes (loopback, or every
    address): every one where the system tells (Linux, Windows), else the common ones
    probed (macOS lists other users' sockets only to root). A port held on a LAN address
    does not stop the program from serving it on 127.0.0.1."""
    try:
        listening = {
            c.laddr.port for c in psutil.net_connections("inet")
            if c.status == psutil.CONN_LISTEN and c.laddr.ip in LOOPBACK_OR_ANY
        }  # fmt: skip
    except (psutil.Error, OSError):
        listening = set()
    return listening | {p for p in COMMON_PORTS if host_of(p)}


def host_of(port: int) -> str | None:
    """The loopback address something listens on at `port`, or None (a port a program printed may be no port at all)."""
    for family, host in ((socket.AF_INET, "127.0.0.1"), (socket.AF_INET6, "::1")):
        try:
            with socket.socket(family, socket.SOCK_STREAM) as probe:
                probe.settimeout(0.2)
                if probe.connect_ex((host, port)) == 0:
                    return host
        except (OSError, OverflowError):
            continue
    return None


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]
