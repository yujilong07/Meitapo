from __future__ import annotations

import asyncio
import hashlib
import html
import json
import signal
import time
from pathlib import Path

import httpx
import pytest
from conftest import load_profile
from fastapi.testclient import TestClient
from gguf_writer import dense_model
from starlette.websockets import WebSocketDisconnect

from meitapo.agent.workflows import guidance
from meitapo.app.chat import GUIDANCE_NOTE
from meitapo.app import runtime as runtime_module
from meitapo.app.chat import TITLE_LENGTH, Chat, ChatError, ChatService, Message, title_of
from meitapo.app.titles import named
from meitapo.app.events import EventBus
from meitapo.app.runtime import ModelRuntime, Phase, RuntimeBusy, RuntimeDeps
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.calibration import CalibrationStore
from meitapo.engines.llamacpp import EngineError, EngineInstall, Variant
from meitapo.engines.trial import TrialStore
from meitapo.catalog import Catalog
from meitapo.models.store import ModelStore, with_installed
from meitapo.planner import SpeedPreference, plan
from meitapo.planner.planner import raised_reserve
from meitapo.settings import ModelRef, Settings, load_settings, save_settings


def noted(notes: str) -> str:
    """The app's working note after a request, as the model is sent it."""
    return GUIDANCE_NOTE.format(notes=notes)


class RecordingBus(EventBus):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict] = []

    def publish(self, kind: str, **data: object) -> None:
        self.events.append({"type": kind, **data})


def sse(*deltas: dict, timings: dict | None = None) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in deltas]
    if timings:
        lines.append(f"data: {json.dumps({'choices': [], 'timings': timings})}\n\n")
    lines.append("data: [DONE]\n\n")
    return "".join(lines).encode()


# --- chats ------------------------------------------------------------------------------


def _chats(tmp_path: Path, handler, base_url: str | None = "http://model") -> tuple[ChatService, RecordingBus]:
    bus = RecordingBus()
    service = ChatService(
        bus,
        lambda: base_url,
        root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    return service, bus


def _run(service: ChatService, text: str, **kwargs) -> Chat:
    async def scenario() -> Chat:
        chat = service.create()
        service.send(chat.id, text, **kwargs)
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)
        return chat

    return asyncio.run(scenario())


def test_an_answer_streams_in_and_is_saved(tmp_path: Path):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        body = sse(
            {"reasoning_content": "hmm "},
            {"content": "Hel"},
            {"content": "lo"},
            timings={"prompt_n": 5, "cache_n": 20, "predicted_n": 2, "prompt_per_second": 50.0, "predicted_per_second": 10.0},
        )
        return httpx.Response(200, content=body)

    service, bus = _chats(tmp_path, handler)
    chat = _run(service, "  Hi there  ", thinking=True)
    question, answer = chat.messages
    assert question.content == "Hi there" and chat.title == "Hi there"
    assert (answer.content, answer.reasoning, answer.status) == ("Hello", "hmm ", "done")
    assert answer.stats.cached_tokens == 20 and answer.stats.context_used == 27
    # the whole history goes out unchanged, so llama-server can reuse its prompt cache
    assert seen["messages"] == [{"role": "user", "content": f"Hi there\n\n{noted(guidance('Hi there'))}"}]
    assert seen["cache_prompt"] is True
    assert seen["chat_template_kwargs"] == {"enable_thinking": True}
    assert "".join(e["content"] for e in bus.events if e["type"] == "delta") == "Hello"

    reloaded = ChatService(RecordingBus(), lambda: None, root=tmp_path / "chats")
    assert reloaded.get(chat.id).messages[-1].content == "Hello"


def test_stop_keeps_what_was_written(tmp_path: Path):
    async def endless():
        yield b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'
        await asyncio.sleep(30)

    service, _ = _chats(tmp_path, lambda request: httpx.Response(200, content=endless()))

    async def scenario() -> Chat:
        chat = service.create()
        service.send(chat.id, "go")
        await asyncio.sleep(0.2)
        assert service.is_busy(chat.id)
        service.stop(chat.id)
        await asyncio.wait_for(asyncio.gather(service._tasks[chat.id], return_exceptions=True), 5)
        return chat

    answer = asyncio.run(scenario()).messages[-1]
    assert (answer.status, answer.content) == ("stopped", "Hi")


def test_server_errors_are_shown_in_the_answer(tmp_path: Path):
    service, _ = _chats(tmp_path, lambda request: httpx.Response(500, content=b"out of memory"))
    answer = _run(service, "hi").messages[-1]
    assert answer.status == "error" and "HTTP 500" in answer.error and "out of memory" in answer.error


def test_an_error_the_server_sends_in_the_stream_is_shown_not_kept_as_an_answer(tmp_path: Path):
    """llama-server can answer 200 and fail on the way: `data: {"error": ...}`. The half it wrote is no answer."""
    body = b'data: {"choices":[{"delta":{"content":"Half"}}]}\n\ndata: {"error":{"message":"out of memory on the GPU"}}\n\n'
    service, _ = _chats(tmp_path, lambda request: httpx.Response(200, content=body))
    answer = _run(service, "hi").messages[-1]
    assert answer.status == "error" and "out of memory on the GPU" in answer.error


def test_a_stream_that_ends_before_its_end_is_not_an_answer(tmp_path: Path):
    """The connection closes cleanly after a few words (the server was killed, the computer slept): neither a finish
    nor [DONE] came, so what was written is a piece, not the answer."""
    body = b'data: {"choices":[{"delta":{"content":"Half of a sen"}}]}\n\n'
    service, _ = _chats(tmp_path, lambda request: httpx.Response(200, content=body))
    answer = _run(service, "hi").messages[-1]
    assert answer.status == "error" and "cut off" in answer.error


def test_a_stream_that_says_it_finished_is_whole_without_done(tmp_path: Path):
    body = b'data: {"choices":[{"delta":{"content":"All of it."},"finish_reason":"stop"}]}\n\n'
    service, _ = _chats(tmp_path, lambda request: httpx.Response(200, content=body))
    answer = _run(service, "hi").messages[-1]
    assert (answer.status, answer.content) == ("done", "All of it.")


def test_sending_is_refused_when_it_cannot_work(tmp_path: Path):
    service, _ = _chats(tmp_path, lambda r: httpx.Response(200, content=sse()), base_url=None)
    chat = service.create()
    with pytest.raises(ChatError, match="not ready"):
        service.send(chat.id, "hi")
    with pytest.raises(ChatError, match="empty"):
        service.send(chat.id, "   ")


def test_answers_interrupted_by_a_crash_load_as_stopped(tmp_path: Path):
    chat = Chat(messages=[Message(role="user", content="q"), Message(role="assistant", content="partial", status="streaming")])
    (tmp_path / "chats").mkdir()
    (tmp_path / "chats" / f"{chat.id}.json").write_text(chat.model_dump_json())
    (tmp_path / "chats" / "broken.json").write_text("{not json")
    service = ChatService(RecordingBus(), lambda: None, root=tmp_path / "chats")
    assert service.get(chat.id).messages[-1].status == "stopped"
    service.delete(chat.id)
    assert not (tmp_path / "chats" / f"{chat.id}.json").exists()


def test_a_command_running_when_the_app_closed_loads_as_interrupted_never_as_not_run(tmp_path: Path):
    """It ran, maybe in part: the model is told so (a note that says "before it ran"
    would be a lie), and the card says Meitapo closed, not that the user stopped it."""
    from meitapo.app.chat import INTERRUPTED_RUNNING, CommandView, ToolCall

    ran = ToolCall(id="a", name="run_command", command=CommandView(command="npm install", cwd="~/x", status="running"))
    asked = ToolCall(id="b", name="run_command", status="awaiting", command=CommandView(command="ls", cwd="~/x"))
    chat = Chat(messages=[Message(role="user", content="q"), Message(role="assistant", tool_calls=[ran, asked])])
    (tmp_path / "chats").mkdir()
    (tmp_path / "chats" / f"{chat.id}.json").write_text(chat.model_dump_json())
    loaded = ChatService(RecordingBus(), lambda: None, root=tmp_path / "chats").get(chat.id).messages[-1].tool_calls
    assert (loaded[0].status, loaded[0].command.status, loaded[0].output) == ("rejected", "interrupted", INTERRUPTED_RUNNING)
    assert (loaded[1].status, loaded[1].command.status, loaded[1].output) == ("rejected", "pending", "Interrupted before it ran.")


# --- the model runtime ------------------------------------------------------------------


class FakeServer:
    def __init__(self, command: list[str], port: int, log: Path) -> None:
        self.command = command
        self.base_url = f"http://127.0.0.1:{port}"
        self.started = False
        self.low_priority = False
        self.alive = True
        self.code = 1  # how it ends when it dies
        self.restarts = 0

    def start(self, timeout: float = 600.0) -> None:
        self.started = True

    def restart(self, timeout: float = 600.0) -> None:
        self.restarts += 1
        self.started = self.alive = True

    @property
    def running(self) -> bool:
        return self.started and self.alive

    @property
    def exit_code(self) -> int | None:
        return None if self.running else self.code

    def stop(self) -> None:
        self.alive = False

    def log_tail(self, lines: int = 25) -> str:
        return "fake log"


def _not_measured(base_url: str, on_gpu: bool):
    raise httpx.ConnectError("not measured in this test")


def _deps(tmp_path: Path, *, engine: bool = True) -> tuple[RuntimeDeps, list[FakeServer]]:
    store = ModelStore(tmp_path / "models")
    model_file = tmp_path / "Tiny-Q4_K_M.gguf"
    model_file.write_bytes(dense_model(layers=4))
    store.import_file(model_file)  # id "tiny", may be the main model
    fake_engine = EngineInstall(tag="b1", variant=Variant.CPU, root=tmp_path, server=tmp_path / "llama-server")
    installed = {"engine": engine}
    servers: list[FakeServer] = []

    def make_server(command: list[str], port: int, log: Path, low_priority: bool = False) -> FakeServer:
        servers.append(FakeServer(command, port, log))
        servers[-1].low_priority = low_priority
        return servers[-1]

    def install_engine(client, profile, progress) -> EngineInstall:
        progress(10, 10)
        installed["engine"] = True
        return fake_engine

    deps = RuntimeDeps(
        detect=lambda: load_profile("laptop_i7_mx150_nouveau"),
        store=store,
        find_ollama=lambda: (),
        find_apps=lambda: (),
        calibrations=CalibrationStore(tmp_path / "calibration.json"),
        find_engine=lambda: fake_engine if installed["engine"] else None,
        install_engine=install_engine,
        http_client=lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
        make_server=make_server,
        measure=_not_measured,
        libraries=lambda os_name: frozenset(),
        trial_size=lambda client, profile: None,
        trials=TrialStore(tmp_path / "trial.json"),
        settings_path=tmp_path / "settings.json",
        logs_dir=tmp_path / "logs",
    )
    return deps, servers


def test_first_run_asks_then_installs_and_launches(tmp_path: Path):
    deps, servers = _deps(tmp_path, engine=False)
    bus = RecordingBus()
    runtime = ModelRuntime(bus, deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.NEEDS_SETUP
    choices = runtime.state.choices
    assert choices[0].recommended and not choices[0].installed  # the plan's pick comes first
    assert any(c.id == "tiny" and c.installed and not c.recommended for c in choices)

    runtime.choose("tiny", "Q4_K_M")
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert runtime.state.engine_installed and runtime.state.model.model_id == "tiny"
    assert runtime.base_url == servers[-1].base_url
    assert "--no-webui" in servers[-1].command
    assert load_settings(deps.settings_path).main_model == ModelRef(id="tiny", quant="Q4_K_M")
    phases = [e["state"]["phase"] for e in bus.events if e["type"] == "runtime"]
    assert "installing" in phases and phases[-1] == "ready"

    runtime.stop()
    assert not servers[-1].running and runtime.base_url is None


def test_the_users_ollama_models_are_offered_and_run_where_they_lie(tmp_path: Path):
    from test_ollama import FakeOllama

    from meitapo.models.ollama import find_models

    ollama = FakeOllama(tmp_path / "ollama")
    blob = ollama.add("gemma4:12b-it-qat", dense_model(layers=4, **{"general.file_type": 2}))
    ollama.add("vision:4b", b"not a gguf")
    deps, servers = _deps(tmp_path)
    deps.find_ollama = lambda: find_models((tmp_path / "ollama",))
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    choice = next(c for c in runtime.state.choices if c.id == "gemma4-12b-it-qat")
    assert choice.installed and choice.source == "ollama" and choice.name == "gemma4:12b-it-qat"
    assert [s.name for s in runtime.state.found_skipped] == ["vision:4b"]  # said, not hidden

    runtime.choose("gemma4-12b-it-qat", "Q4_0")
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert str(blob) in servers[-1].command  # Ollama's file, not a copy
    runtime.stop()


def test_later_launches_start_the_saved_model_without_asking(tmp_path: Path):
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY
    runtime.stop()


def test_a_new_speed_applies_when_the_model_restarts(tmp_path: Path):
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.speed is SpeedPreference.BALANCED  # what the running model was planned for
    first = servers[-1]

    settings = load_settings(deps.settings_path).model_copy(update={"speed": SpeedPreference.QUALITY})
    save_settings(settings, deps.settings_path)
    assert runtime.state.speed is SpeedPreference.BALANCED  # saved, not applied: the interface says so
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY and runtime.state.speed is SpeedPreference.QUALITY
    assert not first.running and servers[-1].running and runtime.state.model.model_id == "tiny"
    runtime.stop()
    assert runtime.state.speed is None


def test_a_part_of_the_machine_runs_the_model_with_fewer_threads_at_a_lower_priority(tmp_path: Path):
    """The user's share applies when the model starts: fewer threads, a lower priority,
    and a speed measured with the whole machine is said to be an estimate."""
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.share == 100 and not servers[-1].low_priority
    cores = runtime._profile.cpu.physical_cores
    threads = lambda server: int(server.command[server.command.index("--threads") + 1])  # noqa: E731
    assert threads(servers[-1]) == cores

    save_settings(load_settings(deps.settings_path).model_copy(update={"share": 25}), deps.settings_path)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY and runtime.state.share == 25
    assert servers[-1].low_priority and threads(servers[-1]) == max(1, round(cores / 4))
    assert runtime.state.calibrated is False
    runtime.stop()
    assert runtime.state.share is None


def test_a_restart_detects_the_machine_with_the_old_model_stopped(tmp_path: Path):
    """Detected while the old model runs, its own memory counts as taken: on a restart the
    model (Gemma 4 12B on an 8 GB GPU) did not fit where it had just run."""
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    detect, running_then = deps.detect, []

    def detecting():
        running_then.append(any(s.running for s in servers))
        return detect()

    deps.detect = detecting
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    runtime.start()  # the restart the settings' bar asks for
    assert runtime.wait_idle(10)
    assert running_then == [False, False] and runtime.state.phase is Phase.READY
    runtime.stop()


def test_a_share_this_version_does_not_offer_is_the_whole_machine():
    assert Settings.model_validate({"share": 50}).share == 50
    for odd in (60, "50", True, None, -1):
        assert Settings.model_validate({"share": odd, "thinking": True}) == Settings(thinking=True)


def test_choosing_a_missing_model_downloads_it(tmp_path: Path):
    repo, name = "unsloth/Qwen3-0.6B-GGUF", "Qwen3-0.6B-Q4_K_M.gguf"
    data = dense_model(layers=28)

    def hub(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/api/models/{repo}":
            sibling = {"rfilename": name, "size": len(data), "lfs": {"sha256": hashlib.sha256(data).hexdigest()}}
            return httpx.Response(200, json={"siblings": [sibling]})
        if request.url.path == f"/{repo}/resolve/main/{name}":
            return httpx.Response(200, content=data)
        return httpx.Response(404)

    deps, _ = _deps(tmp_path)
    deps.http_client = lambda: httpx.Client(transport=httpx.MockTransport(hub))
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.choose("qwen3-0.6b", "Q4_K_M")
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert deps.store.find("qwen3-0.6b", "Q4_K_M") is not None
    runtime.stop()


def test_a_crashed_model_is_reported(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runtime_module, "WATCH_INTERVAL", 0.05)
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    servers[-1].alive = False
    deadline = time.monotonic() + 3
    while runtime.state.phase is not Phase.ERROR and time.monotonic() < deadline:
        time.sleep(0.02)
    assert runtime.state.phase is Phase.ERROR and "stopped unexpectedly" in runtime.state.error
    assert runtime.state.error_code is None
    assert deps.calibrations.load(deps.detect()) is None  # a crash is not a memory shortage


class FakeSleep:
    """The computer's sleep, as SleepWatch reports it: `pending` seconds at the next look."""

    def __init__(self) -> None:
        self.pending = 0.0

    def slept(self) -> float:
        slept, self.pending = self.pending, 0.0
        return slept


def _wait_for(condition, seconds: float = 3.0) -> None:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)


def test_a_model_on_the_gpu_starts_again_after_the_computer_slept(tmp_path: Path, monkeypatch):
    """2026-12-13, an RTX laptop: the lid closed while the model wrote; after waking,
    llama-server hung at its next step with /health "ok", and the request never ended.
    The chats hear it first (their task goes on after it); the same server, on the same
    port, so an address a long check holds stays good."""
    monkeypatch.setattr(runtime_module, "WATCH_INTERVAL", 0.01)
    deps, servers = _deps(tmp_path)
    deps.detect = lambda: load_profile("laptop_rtx4060_intel_16gb")
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    sleep = FakeSleep()
    deps.sleep_watch = lambda: sleep
    bus = RecordingBus()
    runtime = ModelRuntime(bus, deps)
    watching: list[int] = []  # the watchers that run now
    watch = runtime._watch

    def counted(server, number: int) -> None:
        watching.append(number)
        try:
            watch(server, number)
        finally:
            watching.remove(number)

    runtime._watch = counted  # type: ignore[method-assign]
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY and runtime.state.model.gpu_layers > 0
    url, before = runtime.base_url, len(bus.events)

    sleep.pending = 30.0
    _wait_for(lambda: any(e["type"] == "model_restarted" for e in bus.events[before:]))
    assert servers[-1].restarts == 1 and len(servers) == 1 and runtime.base_url == url
    after = [e["type"] if e["type"] != "runtime" else e["state"]["phase"] for e in bus.events[before:]]
    # The chats wait from the first to the last: a "ready" alone may be about anything.
    assert after == ["model_restart", "loading", "ready", "model_restarted"]
    time.sleep(0.05)
    assert servers[-1].restarts == 1  # once per sleep
    # Started again faster than a watcher looks: the old watcher ends, the server is watched once.
    _wait_for(lambda: len(watching) == 1)
    assert len(watching) == 1
    runtime.stop()


def test_a_model_stuck_in_the_driver_does_not_keep_meitapo_open(tmp_path: Path):
    """The model's process can sit in a GPU driver call where even a kill waits (after a
    failed resume): closing Meitapo says so and goes on."""
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10) and runtime.state.phase is Phase.READY

    def stuck(timeout: float = 10.0) -> None:
        raise EngineError("the model's process did not end, even when killed (stuck in the GPU driver)")

    servers[-1].stop = stuck
    runtime.stop()
    assert runtime.state.phase is Phase.STOPPED


def test_a_model_that_does_not_start_again_after_the_sleep_is_said_so(tmp_path: Path, monkeypatch):
    """Any failure to start again (here the system could not start a process) ends in
    an error the user sees, never "loading" for good with the chats waiting on it."""
    monkeypatch.setattr(runtime_module, "WATCH_INTERVAL", 0.01)
    deps, servers = _deps(tmp_path)
    deps.detect = lambda: load_profile("laptop_rtx4060_intel_16gb")
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    sleep = FakeSleep()
    deps.sleep_watch = lambda: sleep
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10) and runtime.state.phase is Phase.READY

    def fails(timeout: float = 600.0) -> None:
        raise OSError(12, "Cannot allocate memory")

    servers[-1].restart = fails
    bus = runtime.bus
    sleep.pending = 30.0
    _wait_for(lambda: any(e["type"] == "model_restarted" for e in bus.events))
    assert runtime.state.phase is Phase.ERROR and "did not start again" in runtime.state.error
    assert runtime.base_url is None
    runtime.stop()


def test_a_model_in_ram_goes_on_after_the_computer_slept(tmp_path: Path, monkeypatch):
    """RAM keeps its contents through sleep: nothing to start again, no task stopped."""
    monkeypatch.setattr(runtime_module, "WATCH_INTERVAL", 0.01)
    deps, servers = _deps(tmp_path)  # a machine without a usable GPU
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    sleep = FakeSleep()
    deps.sleep_watch = lambda: sleep
    bus = RecordingBus()
    runtime = ModelRuntime(bus, deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.model.gpu_layers == 0
    sleep.pending = 30.0
    _wait_for(lambda: sleep.pending == 0.0)
    time.sleep(0.05)
    assert servers[-1].restarts == 0 and runtime.state.phase is Phase.READY
    assert not any(e["type"] == "model_restart" for e in bus.events)
    runtime.stop()


def test_a_model_killed_for_memory_is_said_so_and_the_next_plan_keeps_more_free(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runtime_module, "WATCH_INTERVAL", 0.05)
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    profile = deps.detect()
    before = plan(profile, with_installed(Catalog.load_default(), deps.store.list())).ram_budget_bytes
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    servers[-1].code = -signal.SIGKILL  # what the OOM killer sends
    servers[-1].alive = False
    deadline = time.monotonic() + 3
    while runtime.state.phase is not Phase.ERROR and time.monotonic() < deadline:
        time.sleep(0.02)
    assert runtime.state.phase is Phase.ERROR and runtime.state.error_code == "model.out_of_memory"
    learned = deps.calibrations.load(profile)
    assert learned is not None and learned.ram_reserve_bytes == raised_reserve(profile)
    after = plan(profile, with_installed(Catalog.load_default(), deps.store.list()), calibration=learned)
    assert after.ram_budget_bytes < before

    runtime.choose("tiny", "Q4_K_M")  # starting again clears the error
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY and runtime.state.error_code is None
    runtime.stop()


def test_installed_models_that_do_not_fit_now_are_shown_but_disabled(tmp_path: Path, monkeypatch):
    real_assign = runtime_module.assign

    def assign(profile, catalog, model_id, *args, **kwargs):
        if model_id == "tiny":
            raise runtime_module.NoFeasiblePlan("too big for free memory")
        return real_assign(profile, catalog, model_id, *args, **kwargs)

    monkeypatch.setattr(runtime_module, "assign", assign)
    deps, _ = _deps(tmp_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    tiny = next(c for c in runtime.state.choices if c.id == "tiny")
    assert not tiny.fits and tiny.needed_bytes > 0 and tiny.installed
    assert all(c.fits for c in runtime.state.choices if c.id != "tiny")


def test_only_one_preparation_at_a_time(tmp_path: Path):
    deps, _ = _deps(tmp_path)
    slow_detect = deps.detect
    deps.detect = lambda: (time.sleep(0.4), slow_detect())[1]
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    with pytest.raises(RuntimeBusy):
        runtime.choose("tiny", "Q4_K_M")
    assert runtime.wait_idle(10)
    runtime.stop()


def test_failures_become_an_error_state_with_the_reason(tmp_path: Path):
    deps, _ = _deps(tmp_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.choose("qwen3-0.6b", "Q4_K_M")  # the hub answers 404
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.ERROR and "not found" in runtime.state.error


# --- the local API --------------------------------------------------------------------------

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"


def _app(tmp_path: Path):
    bus = EventBus()
    deps, _ = _deps(tmp_path)
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><html><head><title>Meitapo</title></head></html>")
    ctx = AppContext(
        bus=bus,
        runtime=ModelRuntime(bus, deps),
        chats=ChatService(bus, lambda: None, root=tmp_path / "chats"),
        token="secret",
        port=PORT,
        static_dir=static,
        settings_path=tmp_path / "settings.json",
    )
    return create_app(ctx), ctx


def test_api_needs_the_token_and_a_local_host(tmp_path: Path):
    app, _ = _app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/state").status_code == 403
        assert client.get("/api/state", headers={TOKEN_HEADER: "wrong"}).status_code == 403
        state = client.get("/api/state", headers={TOKEN_HEADER: "secret"})
        assert state.status_code == 200 and state.json()["runtime"]["phase"] == "detecting"
        assert state.json()["tasks_revision"] > 0  # which list of the tasks is newer (tests/test_tasks.py)
    with TestClient(app, base_url=f"http://evil.example:{PORT}") as client:  # DNS rebinding
        assert client.get("/api/state", headers={TOKEN_HEADER: "secret"}).status_code == 403


def test_the_interface_is_served_with_a_strict_content_policy(tmp_path: Path):
    app, _ = _app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        page = client.get("/")
    assert page.status_code == 200 and "<title>Meitapo" in page.text
    assert "script-src 'self'" in page.headers["Content-Security-Policy"]


def test_events_reach_the_window_but_not_other_origins(tmp_path: Path):
    app, ctx = _app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        with pytest.raises(WebSocketDisconnect):
            evil = {"origin": "http://evil.example", "host": f"127.0.0.1:{PORT}"}
            with client.websocket_connect("/api/events?token=secret", headers=evil) as ws:
                ws.receive_json()
        # The test client sends Host "testserver" on websockets unless told otherwise.
        window = {"origin": ORIGIN, "host": f"127.0.0.1:{PORT}"}
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/api/events?token=wrong", headers=window) as ws:
                ws.receive_json()
        with client.websocket_connect("/api/events?token=secret", headers=window) as ws:
            ctx.bus.publish("hello", n=1)
            assert ws.receive_json()["type"] == "hello"


def test_chats_and_settings_over_the_api(tmp_path: Path):
    app, _ = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        chat = client.post("/api/chats", headers=headers).json()
        refused = client.post(f"/api/chats/{chat['id']}/messages", headers=headers, json={"text": "hi"})
        assert refused.status_code == 409  # the model is not running yet
        assert client.get("/api/chats/nope", headers=headers).status_code == 404
        assert client.patch("/api/settings", headers=headers, json={"thinking": True}).json()["thinking"] is True
        shown = client.patch("/api/settings", headers=headers, json={"search_key": " brave-key \n"}).json()
        assert shown["search_key_set"] is True and "brave-key" not in json.dumps(shown)  # never sent back
        assert "brave-key" not in client.get("/api/state", headers=headers).text
        assert client.patch("/api/settings", headers=headers, json={"speed": "quality"}).json()["speed"] == "quality"
        assert client.patch("/api/settings", headers=headers, json={"speed": "turbo"}).status_code == 422
        assert client.patch("/api/settings", headers=headers, json={"share": 50}).json()["share"] == 50
        assert client.patch("/api/settings", headers=headers, json={"share": 60}).status_code == 422
    assert load_settings(tmp_path / "settings.json").thinking is True
    assert load_settings(tmp_path / "settings.json").search_key == "brave-key"
    assert load_settings(tmp_path / "settings.json").speed is SpeedPreference.QUALITY
    assert load_settings(tmp_path / "settings.json").share == 50
    assert (tmp_path / "settings.json").stat().st_mode & 0o077 == 0  # the key: readable by the user only


def test_the_appearance_is_kept_by_the_core_and_served_with_the_page(tmp_path: Path):
    """The window runs in private mode on a new port each launch: it can keep nothing itself."""
    app, _ = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}

    def served(page: str) -> dict:
        return json.loads(html.unescape(page.split('<meta name="meitapo-appearance" content="')[1].split('"')[0]))

    with TestClient(app, base_url=ORIGIN) as client:
        assert served(client.get("/").text)["theme"] == "system"
        look = {"theme": "dark", "accent": "teal", "density": "compact", "size": 16, "language": "en",
                "reduce_motion": True, "detail": "brief", "sidebar_width": 236, "list_width": 336, "diff_view": "split"}
        shown = client.patch("/api/settings", headers=headers, json={"appearance": look}).json()
        assert shown["appearance"] == look
        page = client.get("/")
        assert page.headers["Cache-Control"] == "no-store" and "script-src 'self'" in page.headers["Content-Security-Policy"]
        assert served(page.text) == look
        assert client.get("/index.html").text == page.text
        for bad in ({"size": 40}, {"theme": "neon"}, {"accent": "neon"}, {"detail": "tiny"}, {"diff_view": "wide"}):
            assert client.patch("/api/settings", headers=headers, json={"appearance": look | bad}).status_code == 422
    assert load_settings(tmp_path / "settings.json").appearance.accent == "teal"
    (tmp_path / "settings.json").write_text('{"speed": "fast"}')  # saved by a version without it
    assert load_settings(tmp_path / "settings.json").appearance.theme == "system"


def test_the_pane_widths_are_kept_by_the_core_within_their_range(tmp_path: Path):
    """The edges between the panes are dragged by the user: the widths are part of the look,
    kept by the core. A width out of range is refused, and one in a saved file falls back alone."""
    app, _ = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        shown = client.patch("/api/settings", headers=headers, json={"appearance": {"sidebar_width": 300, "list_width": 420}}).json()
        assert shown["appearance"]["sidebar_width"] == 300 and shown["appearance"]["list_width"] == 420
        for bad in ({"sidebar_width": 100}, {"list_width": 900}):
            assert client.patch("/api/settings", headers=headers, json={"appearance": bad}).status_code == 422
    assert load_settings(tmp_path / "settings.json").appearance.list_width == 420
    (tmp_path / "settings.json").write_text(json.dumps({"appearance": {"sidebar_width": 9999, "list_width": 400}}))
    look = load_settings(tmp_path / "settings.json").appearance
    assert (look.sidebar_width, look.list_width) == (236, 400)


def test_a_look_saved_by_another_version_never_resets_the_settings(tmp_path: Path):
    """The accents of the first look become the nearest current ones; a part of the look this
    version cannot read falls back alone, and the folders, rules and model stay."""
    path = tmp_path / "settings.json"
    saved = {"speed": "fast", "command_rules": [{"pattern": "npm test *", "effect": "allow"}]}
    path.write_text(json.dumps(saved | {"appearance": {"accent": "cyan", "theme": "dark", "size": 15}}))
    look = load_settings(path).appearance
    assert (look.accent, look.theme, look.size) == ("teal", "dark", 15)
    for old, now in {"acid": "blue", "magenta": "pink", "amber": "blue", "white": "graphite"}.items():
        path.write_text(json.dumps({"appearance": {"accent": old}}))
        assert load_settings(path).appearance.accent == now
    path.write_text(json.dumps(saved | {"appearance": {"accent": "neon", "size": 40, "theme": "dark", "detail": "x", "glow": 1}}))
    kept = load_settings(path)
    assert kept.speed is SpeedPreference.FAST and kept.command_rules[0].pattern == "npm test *"
    assert (kept.appearance.accent, kept.appearance.size, kept.appearance.theme) == ("blue", 13, "dark")
    assert kept.appearance.detail == "full"
    path.write_text(json.dumps(saved | {"appearance": "dark"}))
    assert load_settings(path).speed is SpeedPreference.FAST and load_settings(path).appearance.theme == "system"


def test_the_model_is_never_restarted_under_a_task(tmp_path: Path):
    app, ctx = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    task = ctx.chats.tasks.add("chat", "a request", thinking=False)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.post("/api/runtime/restart", headers=headers).status_code == 409  # it would cut the answer off
        task.stage, task.outcome = "done", "answered"
        assert client.post("/api/runtime/restart", headers=headers).json() == {"ok": True}
        assert ctx.runtime.wait_idle(10)
    assert ctx.runtime.state.phase is Phase.NEEDS_SETUP  # planned again (nothing installed to run here)


def test_a_gpu_build_that_sees_no_gpu_is_replaced_and_the_gpu_is_pinned(tmp_path: Path):
    from meitapo.engines.devices import parse_devices
    from meitapo.hardware.types import Note

    deps, servers = _deps(tmp_path)
    blind = EngineInstall(
        tag="b1", variant=Variant.CUDA, root=tmp_path, server=tmp_path / "llama-server",
        devices=parse_devices("Available devices:\n  (none)\n"),
    )  # fmt: skip
    vulkan = EngineInstall(
        tag="b2", variant=Variant.VULKAN, root=tmp_path, server=tmp_path / "llama-server",
        devices=parse_devices(
            "Available devices:\n  Vulkan0: Intel(R) Graphics (ADL GT2) (11775 MiB, 4751 MiB free)\n"
            "  Vulkan1: NVIDIA GeForce RTX 4060 Laptop GPU (8188 MiB, 7793 MiB free)\n"
        ),
        notes=(Note(code="engine.build_sees_no_gpu", message="The cuda build ... cannot load libcudart.so.13."),),
    )  # fmt: skip
    current = {"engine": blind}
    deps.detect = lambda: load_profile("laptop_rtx4060_intel_16gb")
    deps.find_engine = lambda: current["engine"]

    def install_engine(client, profile, progress) -> EngineInstall:
        current["engine"] = vulkan
        return vulkan

    deps.install_engine = install_engine
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    # The CUDA build would run everything on the CPU: it counts as not installed.
    assert runtime.state.phase is Phase.NEEDS_SETUP and not runtime.state.engine_installed

    runtime.choose("tiny", "Q4_K_M")
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert runtime.state.engine_notes[0].code == "engine.build_sees_no_gpu"
    command = servers[-1].command
    assert command[command.index("--device") + 1] == "Vulkan1"  # the RTX, not the Intel GPU
    assert runtime.state.model.backend.value == "vulkan"
    runtime.stop()


# --- the first run measures where the model is fastest ---------------------------------------


def _speeds(tps: float):
    from meitapo.engines.bench import Speeds

    return Speeds(short_context=40, short_decode_tps=tps, long_context=1040, long_decode_tps=tps * 0.9,
                  prompt_tokens=1024, prefill_tps=tps * 10)  # fmt: skip


def _measuring(deps: RuntimeDeps, servers: list, gpu_tps: float, cpu_tps: float) -> list[str]:
    """Measure fake servers: on the GPU at gpu_tps, on the CPU at cpu_tps. Returns where it measured."""
    measured = []

    def measure(base_url: str, on_gpu: bool):
        command = next(s.command for s in servers if s.base_url == base_url)
        on_cpu = command[command.index("--n-gpu-layers") + 1] == "0"
        measured.append("cpu" if on_cpu else "gpu")
        return _speeds(cpu_tps if on_cpu else gpu_tps)

    deps.measure = measure
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    return measured


def test_the_first_run_is_measured_once_and_kept(tmp_path: Path):
    deps, servers = _deps(tmp_path)  # a machine without a usable GPU
    measured = _measuring(deps, servers, gpu_tps=0, cpu_tps=30)
    bus = RecordingBus()
    runtime = ModelRuntime(bus, deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert measured == ["cpu"] and len(servers) == 1  # measured while loaded anyway: no reload
    assert runtime.state.calibrated
    phases = [e["state"]["phase"] for e in bus.events if e["type"] == "runtime"]
    assert phases.index("measuring") < phases.index("ready")
    calibration = deps.calibrations.load(deps.detect())
    assert calibration.cpu_bandwidth_gbs and calibration.results[0].model_id == "tiny"

    runtime.choose("tiny", "Q4_K_M")  # the next launch trusts the measurement
    assert runtime.wait_idle(10)
    assert measured == ["cpu"] and runtime.state.phase is Phase.READY
    runtime.stop()


def test_a_failed_measurement_keeps_the_estimates_and_runs(tmp_path: Path):
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY and len(servers) == 1
    assert deps.calibrations.load(deps.detect()) is None
    runtime.stop()


def test_a_fast_gpu_is_not_compared_with_the_cpu(tmp_path: Path):
    deps, servers = _deps(tmp_path)
    deps.detect = lambda: load_profile("laptop_rtx4060_intel_16gb")
    # The tiny test model runs at ~300k tok/s by the CPU estimate; the GPU is far faster.
    measured = _measuring(deps, servers, gpu_tps=5e6, cpu_tps=30)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert measured == ["gpu"] and len(servers) == 1  # the CPU could not come close: not measured
    assert runtime.state.model.placement.value == "gpu"
    runtime.stop()


def test_a_slow_gpu_loses_to_the_cpu_by_measurement(tmp_path: Path):
    deps, servers = _deps(tmp_path)
    deps.detect = lambda: load_profile("laptop_rtx4060_intel_16gb")
    measured = _measuring(deps, servers, gpu_tps=2, cpu_tps=900)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert measured == ["gpu", "cpu"]
    assert runtime.state.model.placement.value == "cpu"  # measured faster here
    assert len(servers) == 2 and not servers[0].running and servers[1].running  # the CPU run is kept
    assert runtime.base_url == servers[1].base_url
    runtime.stop()


def test_a_model_that_dies_while_measured_is_reported(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runtime_module, "WATCH_INTERVAL", 0.01)
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)

    def measure(base_url: str, on_gpu: bool):
        servers[-1].code = -signal.SIGKILL
        servers[-1].alive = False
        time.sleep(0.2)  # the watcher notices
        raise httpx.RemoteProtocolError("server disconnected")

    deps.measure = measure
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.ERROR and runtime.state.error_code == "model.out_of_memory"


# --- trying the CUDA build -------------------------------------------------------------------

VULKAN_DEVICES = (
    "Available devices:\n  Vulkan0: Intel(R) Graphics (ADL GT2) (11775 MiB, 4751 MiB free)\n"
    "  Vulkan1: NVIDIA GeForce RTX 4060 Laptop GPU (8188 MiB, 7793 MiB free)\n"
)
CUDA_DEVICES = "Available devices:\n  CUDA0: NVIDIA GeForce RTX 4060 Laptop GPU (8188 MiB, 7900 MiB free)\n"


def _cuda_laptop(tmp_path: Path, *, cuda_tps: float, vulkan_tps: float, cuda_sees_gpu: bool = True):
    """An RTX laptop running the Vulkan build; the CUDA build can be tried."""
    from meitapo.engines.devices import parse_devices

    deps, servers = _deps(tmp_path)
    deps.detect = lambda: load_profile("laptop_rtx4060_intel_16gb")

    def engine(variant: Variant, listing: str) -> EngineInstall:
        root = tmp_path / str(variant)
        return EngineInstall(tag="b9", variant=variant, root=root, server=root / "llama-server", devices=parse_devices(listing))

    vulkan = engine(Variant.VULKAN, VULKAN_DEVICES)
    cuda = engine(Variant.CUDA, CUDA_DEVICES if cuda_sees_gpu else "Available devices:\n  (none)\n")
    world = {"current": vulkan, "removed": [], "downloads": 0}
    deps.find_engine = lambda: world["current"]
    deps.trial_size = lambda client, profile: 677_000_000

    def install_trial(client, profile, progress):
        world["downloads"] += 1
        return cuda

    deps.install_trial = install_trial
    deps.set_current = lambda e: world.update(current=e)
    deps.remove_engine = lambda e: world["removed"].append(e.variant)

    def measure(base_url: str, on_gpu: bool):
        command = next(s.command for s in servers if s.base_url == base_url)
        return _speeds(cuda_tps if command[0] == str(cuda.server) else vulkan_tps)

    deps.measure = measure
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    return deps, servers, world


def _wait_for(predicate, seconds: float = 3) -> None:
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        time.sleep(0.02)


def test_an_nvidia_gpu_without_cuda_is_offered_the_cuda_build_with_its_size(tmp_path: Path):
    deps, _, _ = _cuda_laptop(tmp_path, cuda_tps=200, vulkan_tps=100)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    _wait_for(lambda: runtime.state.cuda_offer is not None)
    offer = runtime.state.cuda_offer
    assert offer.download_bytes == 677_000_000
    assert offer.current.variant is Variant.VULKAN and offer.current.decode_tps == 90  # measured on the first run
    runtime.stop()


@pytest.mark.parametrize("why", ["cuda installed", "already tried", "no nvidia"])
def test_no_cuda_offer_when_it_would_change_nothing(tmp_path: Path, why: str):
    from meitapo.engines.trial import BuildTrial

    deps, _, _ = _cuda_laptop(tmp_path, cuda_tps=200, vulkan_tps=100)
    if why == "cuda installed":
        deps.libraries = lambda os_name: frozenset({"libcudart.so.13", "libcublas.so.13"})
    elif why == "already tried":
        deps.trials.save(BuildTrial(tried=Variant.CUDA, tag="b9", kept=False))
    else:
        deps.detect = lambda: load_profile("laptop_i7_mx150_nouveau")
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    time.sleep(0.1)
    assert runtime.state.cuda_offer is None
    runtime.stop()


def test_a_faster_cuda_build_is_kept_and_runs(tmp_path: Path):
    deps, servers, world = _cuda_laptop(tmp_path, cuda_tps=200, vulkan_tps=100)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    runtime.try_cuda()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    trial = runtime.state.build_trial
    assert trial.kept and [s.variant for s in trial.speeds] == [Variant.VULKAN, Variant.CUDA]
    assert trial.speeds[1].step_seconds < trial.speeds[0].step_seconds  # the numbers the user sees
    assert world["current"].variant is Variant.CUDA and world["removed"] == []
    assert servers[-1].command[0].endswith("/cuda/llama-server") and runtime.state.model.backend.value == "cuda"
    assert deps.trials.load() == trial and runtime.state.cuda_offer is None  # offered once
    runtime.stop()


def test_a_build_is_measured_with_the_whole_machine_whatever_the_share(tmp_path: Path):
    """The trial measures both builds and keeps their speed as this machine's: measured on
    a quarter of the cores, the machine would look four times slower from then on."""
    deps, servers, _ = _cuda_laptop(tmp_path, cuda_tps=200, vulkan_tps=100)
    save_settings(load_settings(deps.settings_path).model_copy(update={"share": 25}), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    runtime.try_cuda()
    assert runtime.wait_idle(10)
    cores = runtime._profile.cpu.physical_cores
    measured = servers[1:-1]  # the two builds, between the day-to-day runs
    assert len(measured) == 2 and all(not s.low_priority for s in measured)
    assert all(s.command[s.command.index("--threads") + 1] == str(cores) for s in measured)
    assert servers[0].low_priority and servers[-1].low_priority and runtime.state.share == 25
    runtime.stop()


def test_a_cuda_build_that_is_not_faster_is_removed(tmp_path: Path):
    deps, servers, world = _cuda_laptop(tmp_path, cuda_tps=90, vulkan_tps=100)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    runtime.try_cuda()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert not runtime.state.build_trial.kept and world["removed"] == [Variant.CUDA]  # 700 MB freed
    assert world["current"].variant is Variant.VULKAN and servers[-1].command[0].endswith("/vulkan/llama-server")
    runtime.stop()


def test_a_cuda_build_that_sees_no_gpu_is_removed_and_says_why(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(runtime_module, "missing_libraries", lambda root, backend: ("libcublasLt.so.13",))
    deps, servers, world = _cuda_laptop(tmp_path, cuda_tps=200, vulkan_tps=100, cuda_sees_gpu=False)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    runtime.try_cuda()
    assert runtime.wait_idle(10)
    trial = runtime.state.build_trial
    assert not trial.kept and trial.speeds == () and trial.missing == ("libcublasLt.so.13",)
    assert world["removed"] == [Variant.CUDA] and runtime.state.phase is Phase.READY
    runtime.stop()


def test_trying_cuda_needs_a_model_to_measure(tmp_path: Path):
    deps, _, _ = _cuda_laptop(tmp_path, cuda_tps=200, vulkan_tps=100)
    save_settings(Settings(), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.try_cuda()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.ERROR and "model first" in runtime.state.error


def test_trying_cuda_over_the_api_needs_the_token(tmp_path: Path):
    app, ctx = _app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.post("/api/runtime/try-cuda").status_code == 403
        assert client.post("/api/runtime/try-cuda", headers={TOKEN_HEADER: "secret"}).json() == {"ok": True}
    assert ctx.runtime.wait_idle(10)
    assert ctx.runtime.state.phase is Phase.ERROR  # no model chosen yet: nothing to compare on


# --- the saved model does not fit in the memory free now --------------------------------------


def _too_big(monkeypatch, *too_big: str) -> None:
    real_assign = runtime_module.assign

    def assign(profile, catalog, model_id, *args, **kwargs):
        if model_id in too_big:
            raise runtime_module.NoFeasiblePlan(f"{model_id} does not fit in 5.2 GiB of free RAM")
        return real_assign(profile, catalog, model_id, *args, **kwargs)

    monkeypatch.setattr(runtime_module, "assign", assign)


def test_a_model_that_fits_runs_when_the_saved_one_does_not(tmp_path: Path, monkeypatch):
    _too_big(monkeypatch, "tiny")
    deps, servers = _deps(tmp_path)
    small = tmp_path / "Small-Q4_K_M.gguf"
    small.write_bytes(dense_model(layers=4))
    deps.store.import_file(small)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    # Never stuck on an error the retry button cannot fix: the app runs what fits, and says so.
    assert runtime.state.phase is Phase.READY, runtime.state.error
    assert runtime.state.model.model_id == "small"
    substitute = runtime.state.substitute
    assert substitute.wanted_id == "tiny" and substitute.running_name and substitute.needed_bytes > 0
    assert substitute.free_ram_bytes > 0
    assert load_settings(deps.settings_path).main_model.id == "tiny"  # tried again on the next start

    runtime.choose("small", "Q4_K_M")  # the user chose: nothing to explain any more
    assert runtime.wait_idle(10)
    assert runtime.state.substitute is None
    runtime.stop()


def test_when_nothing_installed_fits_the_user_is_asked_with_the_reason(tmp_path: Path, monkeypatch):
    _too_big(monkeypatch, "tiny")
    deps, servers = _deps(tmp_path)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.start()
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.NEEDS_SETUP and runtime.state.error is None
    assert runtime.state.substitute.running_name is None and servers == []


def test_choosing_a_model_that_does_not_fit_is_a_worded_error(tmp_path: Path, monkeypatch):
    deps, _ = _deps(tmp_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    _too_big(monkeypatch, "tiny")
    runtime.choose("tiny", "Q4_K_M")
    assert runtime.wait_idle(10)
    assert runtime.state.phase is Phase.ERROR and runtime.state.error_code == "model.does_not_fit"


def test_the_model_is_told_what_it_is_where_it_runs_and_why(tmp_path: Path, monkeypatch):
    _too_big(monkeypatch, "tiny")
    deps, _ = _deps(tmp_path)
    deps.detect = lambda: load_profile("laptop_rtx4060_intel_16gb")
    small = tmp_path / "Small-Q4_K_M.gguf"
    small.write_bytes(dense_model(layers=4))
    deps.store.import_file(small)
    save_settings(Settings(main_model=ModelRef(id="tiny", quant="Q4_K_M")), deps.settings_path)
    runtime = ModelRuntime(RecordingBus(), deps)
    assert runtime.about() == ""  # nothing runs yet: nothing to say
    runtime.start()
    assert runtime.wait_idle(10)
    about = runtime.about()
    assert runtime.state.model.model_name in about and "RTX 4060" in about and "tokens per second" in about
    assert "estimated" in about  # not measured in this test: never claimed to be
    assert "does not fit" in about and runtime.state.substitute.wanted_name in about
    runtime.stop()


def test_api_refuses_other_origins(tmp_path: Path):
    """CLAUDE.md: Host and Origin checks on the local API; only the WebSocket checked Origin."""
    app, _ = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/state", headers=headers | {"Origin": "http://evil.example"}).status_code == 403
        assert client.get("/api/state", headers=headers | {"Origin": ORIGIN}).status_code == 200
        assert client.get("/api/state", headers=headers).status_code == 200  # same-origin GETs send none
        # The window's own POSTs carry its origin: under "no-referrer" the Fetch standard
        # makes a same-origin POST send "Origin: null", refused above.
        assert client.get("/", headers=headers).headers["Referrer-Policy"] == "same-origin"
        assert client.post("/api/chats", headers=headers | {"Origin": "null"}).status_code == 403


def test_settings_are_created_private_and_updated_as_one_step(tmp_path: Path):
    import stat
    import threading

    from meitapo.settings import load_settings, save_settings, update_settings

    path = tmp_path / "settings.json"
    save_settings(load_settings(path).model_copy(update={"search_key": "k"}), path)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    threads = [
        threading.Thread(target=update_settings, args=(lambda s, n=n: s.model_copy(update={"instructions": s.instructions + str(n)}), path))
        for n in range(20)
    ]  # fmt: skip
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(load_settings(path).instructions) == sorted("".join(str(n) for n in range(20)))  # none lost


def test_a_refusal_carries_its_code_for_the_interface(tmp_path: Path):
    """The core sends data, not English sentences: a refused request names a code (and
    its values) the interface has words for; the English text stays the fallback."""
    app, _ = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        chat = client.post("/api/chats", headers=headers).json()
        sent = client.post(f"/api/chats/{chat['id']}/messages", headers=headers, json={"text": "привіт"})
        assert sent.status_code == 409
        assert sent.json() == {"detail": "the model is not ready yet", "code": "model.not_ready", "params": {}}
        missing = str(tmp_path / "nope")
        shared = client.put("/api/workspaces", headers=headers, json={"workspaces": [{"path": missing, "access": "read"}]})
        assert shared.json()["code"] == "folder.not_folder" and shared.json()["params"] == {"path": missing}
        assert "code" not in client.get("/api/nothing-here", headers=headers).json()  # a plain 404


def test_every_refusal_code_has_words_in_both_languages():
    """A code the core raises with no words in the interface would show English text."""
    import ast
    import re

    root = Path(__file__).resolve().parents[1]
    codes = set()
    for path in (root / "src" / "meitapo").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
            at = 2 if name == "refuse" else 1 if name.endswith(("Error", "Busy", "Refusal")) else None
            if at is not None and len(node.args) > at and isinstance(node.args[at], ast.Constant):
                codes.add(node.args[at].value)
    # Codes set where a review stops (review/service.py's _failure), not raised.
    service = (root / "src" / "meitapo" / "review" / "service.py").read_text(encoding="utf-8")
    codes |= set(re.findall(r'"(review\.[a-z_]+)"', service))
    assert {"model.not_ready", "change.stale", "folder.not_folder", "review.failed"} <= codes
    text = (root / "frontend" / "src" / "lib" / "i18n.ts").read_text(encoding="utf-8")
    uk, en = text.split("\nconst en", 1) if "\nconst en" in text else (text, text)
    for code in sorted(codes):
        key = f'"refusal.{code}"'
        assert key in uk and key in en, code
    assert re.search(r'"refusal\.change\.stale": "[^"]*\{path\}', en)


def test_command_rules_are_checked_and_kept_one_at_a_time(tmp_path: Path):
    """The user's rules for commands (agent/permissions.py) are changed one at a time on the
    rules as saved, so a rule kept from a command card meanwhile is never lost; a pattern
    the app cannot read is refused with a code, never kept."""
    from meitapo.agent.permissions import CommandRule
    from meitapo.settings import load_settings, update_settings

    app, ctx = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    folder = tmp_path / "proj"
    folder.mkdir()
    with TestClient(app, base_url=ORIGIN) as client:
        def add(rule: dict):
            return client.post("/api/command-rules", headers=headers, json=rule)

        assert add({"pattern": " pytest * ", "effect": "allow"}).status_code == 200
        assert add({"pattern": "rm *", "effect": "deny", "folder": str(folder)}).status_code == 200
        # A rule kept from a command card while the settings page was open:
        update_settings(lambda s: s.model_copy(update={"command_rules": (*s.command_rules, CommandRule(pattern="ls *"))}), ctx.settings_path)
        toggled = add({"pattern": "pytest *", "effect": "deny"})  # the same rule: its effect changes
        assert toggled.json()["command_rules"] == [
            {"pattern": "pytest *", "effect": "deny", "folder": ""},
            {"pattern": "rm *", "effect": "deny", "folder": str(folder.resolve())},
            {"pattern": "ls *", "effect": "allow", "folder": ""},
        ]
        bad = add({"pattern": "pytest; rm *"})
        assert bad.status_code == 400 and bad.json()["code"] == "rule.bad_pattern"
        assert bad.json()["params"] == {"pattern": "pytest; rm *"}
        assert add({"pattern": "ls", "folder": "relative/x"}).json()["code"] == "folder.not_folder"
        assert add({"pattern": "rm *", "efect": "deny"}).status_code == 422  # never kept as an allow rule
        folder.rmdir()  # a kept rule's folder removed: it can still be changed and removed
        assert add({"pattern": "rm *", "effect": "allow", "folder": str(folder.resolve())}).status_code == 200
        removed = client.post("/api/command-rules/remove", headers=headers, json={"pattern": "rm *", "folder": str(folder.resolve())})
        assert removed.status_code == 200
    assert [r.pattern for r in load_settings(ctx.settings_path).command_rules] == ["pytest *", "ls *"]


def test_hooks_are_checked_and_kept_one_at_a_time(tmp_path: Path):
    """The user's hooks (agent/hooks.py): made only here, checked, one at a time on the
    hooks as saved; one the app cannot use is refused with a code, never kept."""
    from meitapo.settings import load_settings

    app, ctx = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    folder = tmp_path / "proj"
    folder.mkdir()
    with TestClient(app, base_url=ORIGIN) as client:
        def add(hook: dict):
            return client.post("/api/hooks", headers=headers, json=hook)

        lint = {"event": "after_write", "command": " ruff check {file} ", "match": "*.py", "folder": str(folder)}
        kept = add(lint)
        assert kept.status_code == 200
        assert kept.json()["hooks"] == [
            {"event": "after_write", "command": "ruff check {file}", "match": "*.py", "folder": str(folder.resolve())}
        ]
        assert add(lint).json()["hooks"] == kept.json()["hooks"]  # the same one again: kept once
        assert add({"event": "task_end", "command": "npm test", "folder": str(folder)}).status_code == 200
        for hook, code in [
            ({"event": "task_end", "command": "lint {file}", "folder": str(folder)}, "hook.file_needs_write"),
            ({"event": "before_command", "command": "pytest", "match": "a; b", "folder": str(folder)}, "hook.bad_pattern"),
            ({"event": "after_write", "command": "x", "folder": str(folder)}, "hook.needs_match"),
            ({"event": "after_write", "command": 'echo "{file}x"', "match": "*", "folder": str(folder)}, "hook.file_in_quotes"),
            ({"event": "task_end", "command": "x", "folder": "relative/x"}, "folder.not_folder"),
            ({"event": "task_end", "command": "x", "folder": str(folder / "missing")}, "folder.not_folder"),
        ]:
            refused = add(hook)
            assert (refused.status_code, refused.json()["code"]) == (400, code), hook
        assert add({"event": "on_push", "command": "x", "folder": str(folder)}).status_code == 422
        assert add({"event": "task_end", "command": "x", "folder": str(folder), "evnt": "x"}).status_code == 422
        folder.rmdir()  # a kept hook's folder removed: it can still be removed
        gone = {**lint, "command": "ruff check {file}", "folder": str(folder.resolve())}
        assert client.post("/api/hooks/remove", headers=headers, json=gone).status_code == 200
        assert client.post("/api/hooks", json=lint).status_code in (401, 403)  # the session token
    assert [h.command for h in load_settings(ctx.settings_path).hooks] == ["npm test"]


def test_a_rule_this_version_cannot_read_does_not_reset_the_settings(tmp_path: Path):
    """load_settings falls back to the defaults on any error: one rule from a newer version
    (or a typo) took the deny rules, the folders and the key with it."""
    import json as _json

    from meitapo.settings import load_settings

    path = tmp_path / "settings.json"
    rules = [{"pattern": "rm *", "effect": "deny"}, {"pattern": "ls *", "effect": "ask"}, {"effect": "allow"}, "x"]
    path.write_text(_json.dumps({"search_key": "k", "command_rules": rules}))
    settings = load_settings(path)
    assert settings.search_key == "k"
    assert [(r.pattern, r.effect) for r in settings.command_rules] == [("rm *", "deny"), ("ls *", "deny")]


def test_mcp_servers_are_added_by_the_user_and_their_secrets_stay_in_the_core(tmp_path: Path):
    """Only the user adds servers (the model never reaches the settings); a server's
    environment (tokens) is kept, never sent to the window."""
    from meitapo.settings import load_settings

    app, ctx = _app(tmp_path)
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        def add(**body):
            return client.post("/api/mcp-servers", headers=headers, json={"command": "npx -y srv", **body})

        added = add(name="github", env="GITHUB_TOKEN=ghp_secret\n\nOTHER=a=b")
        assert added.status_code == 200
        view = added.json()["mcp_servers"][0]
        assert view == {"name": "github", "command": ["npx", "-y", "srv"], "enabled": True, "allowed": [], "env_keys": ["GITHUB_TOKEN", "OTHER"]}
        state = client.get("/api/state", headers=headers).json()
        assert "ghp_secret" not in json.dumps(state) and state["mcp"] == []
        assert add(name="github").json()["code"] == "mcp.exists"
        assert add(name="Bad Name").json()["code"] == "mcp.bad_name"
        assert add(name="x", command="  ").json()["code"] == "mcp.no_command"
        assert add(name="y", command="'open").json()["code"] == "mcp.no_command"
        assert add(name="z", env="no equals").json()["code"] == "mcp.bad_env"
        assert client.post("/api/mcp-servers", headers=headers, json={"name": "q", "command": "x", "extra": 1}).status_code == 422
        off = client.post("/api/mcp-servers/enable", headers=headers, json={"name": "github", "enabled": False})
        assert off.json()["mcp_servers"][0]["enabled"] is False
        missing = client.post("/api/mcp-servers/remove", headers=headers, json={"name": "nope"})
        assert missing.status_code == 404 and missing.json()["code"] == "mcp.missing"
    kept = load_settings(ctx.settings_path).mcp_servers[0]
    assert kept.env == {"GITHUB_TOKEN": "ghp_secret", "OTHER": "a=b"} and kept.enabled is False
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.post("/api/mcp-servers/remove", headers=headers, json={"name": "github"}).json()["mcp_servers"] == []


def test_an_mcp_server_this_version_cannot_read_is_left_out_alone(tmp_path: Path):
    import json as _json

    from meitapo.settings import load_settings

    path = tmp_path / "settings.json"
    servers = [{"name": "ok", "command": ["x"]}, {"name": "bad"}, 5]
    path.write_text(_json.dumps({"search_key": "k", "mcp_servers": servers}))
    settings = load_settings(path)
    assert settings.search_key == "k" and [s.name for s in settings.mcp_servers] == ["ok"]


def test_a_task_is_named_after_the_first_line_of_its_request_cut_at_a_word():
    """The list shows one line per task: the request's first line that says something,
    never cut in the middle of a word, without trailing punctuation or markdown marks."""
    assert title_of("  Fix the login page.  ") == "Fix the login page"
    assert title_of("\n\n# Shop API\n\nEndpoints: /books, /orders") == "Shop API"
    assert title_of("Чому тест падає?") == "Чому тест падає?"
    long = "Перепиши модуль оплати так, щоб він приймав картки, Apple Pay і перекази з рахунку"
    cut = title_of(long)
    assert len(cut) <= TITLE_LENGTH and cut.endswith("…") and long.startswith(cut[:-1])
    assert long[len(cut) - 1] == " "  # it ends where a word ends
    assert title_of("x" * 200) == "x" * (TITLE_LENGTH - 1) + "…"  # one long word is still cut
    # only real markers go: a ticket number, a flag or bold text is part of the name
    assert title_of("#123 crash on login") == "#123 crash on login"
    assert title_of("-v flag is ignored") == "-v flag is ignored"
    assert title_of("**Bold** idea") == "**Bold** idea"
    assert title_of("1. Add a cart\n2. Add payments") == "Add a cart"
    assert title_of("```python\nprint(1)\n```") == "print(1)"
    assert title_of("Wait...") == "Wait..." and title_of("Ну…") == "Ну…"
    assert title_of("?") == "?" and title_of("...") == "..."
    # the queue names a task by the same rule as the list
    from meitapo.app.tasks import Task

    assert Task(chat_id="c", request="# Shop API\n\nEndpoints: /books, /orders").title == "Shop API"


def test_a_task_can_be_renamed_and_the_name_stays(tmp_path: Path):
    app, ctx = _app(tmp_path)
    chat = ctx.chats.create()
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        shown = client.patch(f"/api/chats/{chat.id}", headers=headers, json={"title": "  Кошик\n  покупця  "})
        assert shown.status_code == 200 and shown.json()["title"] == "Кошик покупця"
        assert next(c for c in client.get("/api/state", headers=headers).json()["chats"] if c["id"] == chat.id)["title"] == "Кошик покупця"
        empty = client.patch(f"/api/chats/{chat.id}", headers=headers, json={"title": "   "})
        assert empty.status_code == 409 and empty.json()["code"] == "chat.title_empty"
        assert client.patch("/api/chats/nope", headers=headers, json={"title": "x"}).status_code == 404
    reloaded = ChatService(RecordingBus(), lambda: None, root=tmp_path / "chats")
    assert reloaded.get(chat.id).title == "Кошик покупця"


def test_the_models_name_for_a_task_is_cleaned_or_refused():
    assert named("«Кошик і оплата».", 48) == "Кошик і оплата"
    assert named('"Shop API"\n\nThis names the task.', 48) == "Shop API"
    assert named("**Підрахунок рядків**", 48) == "Підрахунок рядків"
    assert named("# Налаштування CI!", 48) == "Налаштування CI"
    assert named("C++: збірка", 48) == "C++: збірка"
    assert named("", 48) is None and named("  \n ", 48) is None
    assert named("<tool_call>answer</tool_call>", 48) is None
    assert named("один два три чотири п'ять шість сім вісім дев'ять десять одинадцять", 48) is None
    assert len(named("Дуже довга назва " + "слово " * 8, 30) or "") <= 30
    assert named("Назва: Кошик і оплата", 48) == "Кошик і оплата"
    assert named("Відповідь: Вмію виконувати різноманітні дії", 48) == "Вмію виконувати різноманітні дії"
    assert named("__init__ cleanup", 48) == "__init__ cleanup"
    assert named("_Кошик_", 48) == "Кошик"
    assert named("Що зробити далі?", 48) is None
    assert named("Привіт!", 48, answer="Привіт! Чим допомогти?") is None
    assert named("Кошик", 48, answer="Додала кошик і оплату.") == "Кошик"
    # in the request's writing system (Qwen3 1.7B named a Ukrainian request in English)
    assert named("List vs tuple in Python", 48, request="Чим відрізняється список від кортежу?") is None
    assert named("Список і кортеж у Python", 48, request="Чим відрізняється список від кортежу?") == "Список і кортеж у Python"
    assert named("Shop API", 48, request="Build a shop API") == "Shop API"
    assert named("Shop API", 48, request="```\n```") == "Shop API"  # no letters: anything goes


def test_a_name_the_user_gave_before_chats_knew_who_named_them_is_kept(tmp_path: Path):
    root = tmp_path / "chats"
    root.mkdir()
    for title, request in (("Мій звіт", "Порахуй рядки"), ("Порахуй рядки", "Порахуй рядки")):
        chat = Chat(title=title, messages=[Message(role="user", content=request)])
        data = json.loads(chat.model_dump_json())
        del data["named"]  # as saved before
        (root / f"{chat.id}.json").write_text(json.dumps(data))
    service = ChatService(EventBus(), lambda: None, root=root)
    assert sorted((c.title, c.named) for c in service._chats.values()) == [
        ("Мій звіт", "user"), ("Порахуй рядки", "request"),
    ]


def test_the_hardware_shown_has_each_gpus_own_memory():
    from meitapo.app.runtime import _summary

    laptop = _summary(load_profile("laptop_rtx4060_intel_16gb"))
    assert len(laptop.gpus) == len(laptop.gpu_vram_bytes) == 1 and laptop.gpu_vram_bytes[0] > 7 * 1024**3
    mac = _summary(load_profile("macbook_m3_max_64gb"))
    assert mac.gpus and all(v is None for v in mac.gpu_vram_bytes)  # unified memory: the RAM itself


def test_a_task_that_is_not_there_cannot_be_put_next(tmp_path: Path):
    app, _ = _app(tmp_path)
    with TestClient(app, base_url=ORIGIN) as client:
        answer = client.post("/api/tasks/nope/next", headers={TOKEN_HEADER: "secret"})
    assert (answer.status_code, answer.json()["code"]) == (404, "task.missing")
