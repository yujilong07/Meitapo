"""Run llama-server with the settings the planner chose."""

from __future__ import annotations

import concurrent.futures
import ctypes
import os
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from typing import Any
from pathlib import Path

import httpx

from meitapo.calibration import EngineFlags
from meitapo.catalog.spec import Sampling
from meitapo.engines.llamacpp import EngineError
from meitapo.planner import Assignment

DEFAULT_HOST = "127.0.0.1"
LOG_TAIL_LINES = 25


def engine_layers(a: Assignment) -> int:
    """`--n-gpu-layers` for the planned layers on the GPU. llama.cpp counts the output
    layer as one more and fills from the last layer down, so `-ngl N` of N layers left
    layer 0 and its cache in RAM: every token crossed to the CPU (Qwen3.5 9B generated
    39.0 tok/s, 44.7 with -ngl 33; Gemma 4 12B 30.0 and 32.8). The plan's layers and the
    output layer, or none."""
    return a.gpu_layers + 1 if a.gpu_layers > 0 else 0


def server_command(
    server: Path,
    model_path: Path,
    a: Assignment,
    *,
    threads: int,
    host: str = DEFAULT_HOST,
    port: int,
    webui: bool = True,
    flags: EngineFlags | None = None,
    sampling: Sampling | None = None,
    device: Sequence[str] = (),
    slot_dir: Path | None = None,
) -> list[str]:
    """The llama-server command line. `flags`: the settings `meitapo bench --tune` found
    fastest on this machine (None: llama.cpp's defaults). `sampling`: the model authors'
    settings, the server's defaults for every request that does not set its own.
    `device`: `--device` and the planned GPUs (engines/devices.py `device_args`).
    `slot_dir`: where its prompt cache may be saved (`save_slot`), for a restart that
    should not read the whole conversation again."""
    command = [
        str(server),
        "--model", str(model_path),
        "--alias", a.model_id,
        "--ctx-size", str(a.context),
        "--n-gpu-layers", str(engine_layers(a)),
        # Generation is memory-bound: one thread per physical core is the sweet spot.
        "--threads", str(threads),
        "--parallel", "1",  # one agent at a time; all of the context goes to it
        "--host", host,
        "--port", str(port),
    ]  # fmt: skip
    if a.cpu_expert_layers:  # MoE: these layers' experts stay in RAM, all else on the GPU
        command += ["--n-cpu-moe", str(a.cpu_expert_layers)]
    if a.kv_cache_type != "f16":
        # A quantised V cache requires flash attention.
        command += ["--cache-type-k", a.kv_cache_type, "--cache-type-v", a.kv_cache_type, "--flash-attn", "on"]
    elif flags is not None and flags.flash_attn != "auto":
        command += ["--flash-attn", flags.flash_attn]
    if flags is not None and flags.threads_batch:
        command += ["--threads-batch", str(flags.threads_batch)]
    command += device
    if sampling is not None:
        for flag, value in (
            ("--temp", sampling.temperature), ("--top-p", sampling.top_p),
            ("--top-k", sampling.top_k), ("--min-p", sampling.min_p),
        ):  # fmt: skip
            if value is not None:
                command += [flag, f"{value:g}"]
    if slot_dir is not None:
        command += ["--slot-save-path", str(slot_dir)]
    if not webui:
        command.append("--no-webui")
    return command


# Saving or restoring the cache writes or reads as much as the context holds (gigabytes).
SLOT_TIMEOUT = 300.0


def save_slot(base_url: str, filename: str) -> bool:
    """Save the server's prompt cache (slot 0: one agent at a time) into its slot folder.
    False when it could not (an older build, no slot folder): the next prompt is then
    read again in full, slower but the same."""
    return _slot(base_url, "save", filename)


def restore_slot(base_url: str, filename: str) -> bool:
    return _slot(base_url, "restore", filename)


def _slot(base_url: str, action: str, filename: str) -> bool:
    try:
        response = httpx.post(
            f"{base_url}/slots/0", params={"action": action}, json={"filename": filename}, timeout=SLOT_TIMEOUT
        )
    except httpx.HTTPError:
        return False
    return response.status_code == 200


def killed_for_memory(exit_code: int | None) -> bool:
    """Whether the system killed the server, which on Linux means memory ran out: the
    kernel's OOM killer and systemd-oomd both send SIGKILL, and we only ever stop it
    with SIGTERM. (Windows and macOS report no such signal; there it reads as a crash.)"""
    sigkill = getattr(signal, "SIGKILL", None)
    return sigkill is not None and exit_code == -sigkill


# How much lower a model given part of the machine runs (POSIX nice): the user's own
# programs get the CPU first; with the CPU idle the model still gets all it may use.
LOW_PRIORITY = 10


def lower_priority(pid: int) -> None:
    """Run a started process at LOW_PRIORITY (POSIX nice), set from Meitapo itself: no code
    runs in the child between fork and exec. A process already lower stays as it is."""
    if os.name != "posix":
        return
    try:
        if os.getpriority(os.PRIO_PROCESS, pid) < LOW_PRIORITY:
            os.setpriority(os.PRIO_PROCESS, pid, LOW_PRIORITY)
    except OSError:
        pass  # it ended already, or the system does not allow it: it runs as it is


def _die_with_parent() -> None:
    """Linux: have the kernel send SIGTERM to the server if Meitapo dies,
    even by SIGKILL, so a model never keeps holding RAM on its own."""
    PR_SET_PDEATHSIG = 1
    ctypes.CDLL(None, use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


class _Spawner:
    """Starts child processes from one thread that lives as long as Meitapo.

    Linux sends the PR_SET_PDEATHSIG signal when the *thread* that started the
    child exits, not the process. Started from a short-lived worker thread (as
    the desktop app does), the server would be killed the moment the worker
    finished.
    """

    def __init__(self) -> None:
        self._requests: queue.Queue[tuple[concurrent.futures.Future[Any], tuple, dict]] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def popen(self, *args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._serve, name="meitapo-spawner", daemon=True)
                self._thread.start()
        future: concurrent.futures.Future[subprocess.Popen[bytes]] = concurrent.futures.Future()
        self._requests.put((future, args, kwargs))
        return future.result()

    def _serve(self) -> None:
        while True:
            future, args, kwargs = self._requests.get()
            try:
                future.set_result(subprocess.Popen(*args, **kwargs))
            except BaseException as exc:  # handed to the caller
                future.set_exception(exc)


_spawner = _Spawner()


def spawn_bound(*args: Any, **kwargs: Any) -> subprocess.Popen[bytes]:
    """Starts a child that lives as long as Meitapo and no longer: from the spawner thread, so it does not die
    with the worker that asked, and on Linux with the kernel's PR_SET_PDEATHSIG, so it is stopped when Meitapo
    ends even by SIGKILL (what it started itself is stopped by the caller with its process group)."""
    if sys.platform.startswith("linux"):
        kwargs["preexec_fn"] = _die_with_parent
    return _spawner.popen(*args, **kwargs)


def free_port(host: str = DEFAULT_HOST) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def port_is_free(port: int, host: str = DEFAULT_HOST) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, port))
        except OSError:
            return False
        return True


class LlamaServer:
    """A llama-server process: start, wait until the model is loaded, stop.

    Use as a context manager so the process never outlives us.
    """

    def __init__(self, command: Sequence[str], *, host: str, port: int, log_path: Path, low_priority: bool = False) -> None:
        self.command = list(command)
        self.low_priority = low_priority  # the model has part of the machine: others' programs go first
        self.base_url = f"http://{host}:{port}"
        self.log_path = log_path
        self._process: subprocess.Popen[bytes] | None = None
        self.started_at = 0.0  # time.monotonic() when the running process was started

    @property
    def running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    @property
    def exit_code(self) -> int | None:
        """How the process ended (negative: the signal that killed it); None while it runs."""
        return self._process.poll() if self._process is not None else None

    def start(self, timeout: float = 600.0) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.log_path.open("ab") as log:
            self._process = _spawner.popen(
                self.command,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                # Ctrl-C reaches us, and we stop the server cleanly.
                start_new_session=os.name == "posix",
                preexec_fn=_die_with_parent if sys.platform.startswith("linux") else None,
                # Windows: the class is set at creation; POSIX: right after (lower_priority).
                creationflags=getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) if self.low_priority else 0,
            )
        self.started_at = time.monotonic()
        if self.low_priority:
            lower_priority(self._process.pid)
        deadline = time.monotonic() + timeout
        with httpx.Client(timeout=2.0) as client:
            while time.monotonic() < deadline:
                code = self._process.poll()
                if code is not None:
                    raise EngineError(f"llama-server exited with code {code}:\n{self.log_tail()}")
                try:
                    if client.get(f"{self.base_url}/health").status_code == 200:
                        return
                except httpx.TransportError:
                    pass  # not listening yet
                time.sleep(0.25)
        self.stop()
        raise EngineError(f"llama-server did not become ready in {timeout:.0f}s:\n{self.log_tail()}")

    def wait(self) -> int:
        """Block until the server exits on its own."""
        assert self._process is not None
        return self._process.wait()

    def stop(self, timeout: float = 10.0) -> None:
        """End the process, killed if it does not end in `timeout`. EngineError when even
        the kill does not end it (stuck in a GPU driver call after a failed resume): it
        still holds its port and its memory, so nothing may start in its place."""
        if not self.running:
            return
        assert self._process is not None
        self._process.terminate()
        try:
            self._process.wait(timeout)
        except subprocess.TimeoutExpired:
            self._process.kill()
            try:
                self._process.wait(timeout)
            except subprocess.TimeoutExpired:
                raise EngineError(
                    "the model's process did not end, even when killed (stuck in the GPU driver)"
                ) from None

    def restart(self, timeout: float = 600.0) -> None:
        """Stop it (killed if it does not end) and start it again with the same command and
        port: a request sent to `base_url` later reaches the new process. EngineError when
        the old one cannot be ended."""
        self.stop()
        self.start(timeout)

    def log_tail(self, lines: int = LOG_TAIL_LINES) -> str:
        try:
            text = self.log_path.read_text(errors="replace")
        except OSError:
            return "(no log)"
        return "\n".join(text.splitlines()[-lines:])

    def __enter__(self) -> LlamaServer:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()
