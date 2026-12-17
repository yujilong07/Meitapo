"""The reviewer: a stronger installed model reviews the main model's work (decision 55)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from conftest import load_profile
from gguf_writer import dense_model
from scripted import run_task, words
from test_app import FakeServer, RecordingBus, _deps
from test_supervisor import ENDS, LIBRARY, NO_PLAN, PASS, REAL, write

from meitapo.app import runtime as runtime_module
from meitapo.app.reviewer import Helper, Reviewer, ReviewerError
from meitapo.app.runtime import ModelRuntime, Phase
from meitapo.catalog import Catalog
from meitapo.engines.llamacpp import EngineError
from meitapo.planner import ReviewerChoice, assign, choose_reviewer

CATALOG = Catalog.load_default()
EVERYTHING = {(m.id, q) for m in CATALOG for q in m.quants}


# -- which model reviews ---------------------------------------------------------------


def test_a_stronger_model_reviews_beside_the_main_one_when_both_fit():
    server = load_profile("server_2x_rtx3090_128gb")
    main = assign(server, CATALOG, "qwen3-8b", "Q4_K_M")
    choice = choose_reviewer(server, CATALOG, main, EVERYTHING)
    assert choice is not None and choice.alongside
    reviewer = CATALOG.get(choice.assignment.model_id)
    assert reviewer.score >= 1.5 * CATALOG.get("qwen3-8b").score and "reviewer" in reviewer.roles


def test_a_stronger_model_that_does_not_fit_beside_it_reviews_in_its_place():
    laptop = load_profile("laptop_rtx4060_intel_16gb")
    main = assign(laptop, CATALOG, "qwen3-1.7b", "Q4_K_M")
    choice = choose_reviewer(laptop, CATALOG, main, EVERYTHING)
    assert choice is not None and not choice.alongside
    assert choice.assignment.est_decode_tps >= 3.0  # a review still ends in minutes


@pytest.mark.parametrize("profile", ["laptop_cpu_only_8gb", "sbc_arm_2gb"])
def test_where_nothing_stronger_runs_the_model_reviews_itself(profile: str):
    weak = load_profile(profile)
    for model_id in ("qwen3-1.7b", "qwen3-0.6b"):
        try:
            main = assign(weak, CATALOG, model_id, "Q4_K_M")
        except Exception:
            continue
        choice = choose_reviewer(weak, CATALOG, main, EVERYTHING)
        assert choice is None or choice.assignment.est_decode_tps >= 3.0


def test_only_installed_clearly_stronger_reviewers_are_taken():
    server = load_profile("server_2x_rtx3090_128gb")
    main = assign(server, CATALOG, "qwen3-8b", "Q4_K_M")
    assert choose_reviewer(server, CATALOG, main, set()) is None  # nothing installed
    assert choose_reviewer(server, CATALOG, main, {("qwen3-8b", "Q8_0")}) is None  # itself
    assert choose_reviewer(server, CATALOG, main, {("llama-3.1-8b", "Q4_K_M")}) is None  # as strong
    assert choose_reviewer(server, CATALOG, main, {("qwen3-235b-a22b", "Q4_K_M")}) is None  # no reviewer role
    found = choose_reviewer(server, CATALOG, main, {("phi-4", "Q4_K_M"), ("qwen3-4b", "Q4_K_M")})
    assert found is not None and found.assignment.model_id == "phi-4"


# -- one review ---------------------------------------------------------------------------


class Main:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def pause(self) -> None:
        self.calls.append("pause")

    def resume(self) -> None:
        self.calls.append("resume")


def _choice(alongside: bool) -> ReviewerChoice:
    laptop = load_profile("laptop_rtx4060_intel_16gb")
    return ReviewerChoice(assignment=assign(laptop, CATALOG, "qwen3-8b", "Q4_K_M"), alongside=alongside)


def test_in_its_place_the_main_model_makes_way_and_comes_back(tmp_path: Path):
    main, servers = Main(), []

    def make(choice: ReviewerChoice) -> FakeServer:
        servers.append(FakeServer([], 9, tmp_path / "log"))
        return servers[-1]

    reviewer = Reviewer(_choice(alongside=False), make, main)
    with reviewer.session() as helper:
        assert main.calls == ["pause"] and servers[0].running
        assert helper.model_id == "qwen3-8b" and not helper.alongside
    assert main.calls == ["pause", "resume"] and not servers[0].running  # its memory is free again


def test_beside_it_the_main_model_keeps_running(tmp_path: Path):
    main = Main()
    reviewer = Reviewer(_choice(alongside=True), lambda c: FakeServer([], 9, tmp_path / "log"), main)
    with reviewer.session():
        pass
    assert main.calls == []


def test_a_reviewer_that_does_not_start_gives_the_main_model_back(tmp_path: Path):
    class Broken(FakeServer):
        def start(self, timeout: float = 600.0) -> None:
            raise RuntimeError("out of memory")

    main = Main()
    reviewer = Reviewer(_choice(alongside=False), lambda c: Broken([], 9, tmp_path / "log"), main)
    with pytest.raises(ReviewerError):
        with reviewer.session():
            pass
    assert main.calls == ["pause", "resume"]


# -- in the app ---------------------------------------------------------------------------


def _with_stronger(tmp_path: Path, profile: str = "") -> tuple[ModelRuntime, list[FakeServer]]:
    deps, servers = _deps(tmp_path)
    if profile:
        deps.detect = lambda: load_profile(profile)
    bigger = tmp_path / "Bigger-Q4_K_M.gguf"
    bigger.write_bytes(dense_model(layers=24))
    deps.store.import_file(bigger)  # "bigger": main and reviewer, six times the layers of "tiny"
    deps.slots_dir = tmp_path / "slots"
    runtime = ModelRuntime(RecordingBus(), deps)
    runtime.choose("tiny", "Q4_K_M")
    assert runtime.wait_idle(10) and runtime.state.phase is Phase.READY, runtime.state.error
    return runtime, servers


def test_the_app_names_its_reviewer_and_the_main_model_can_save_its_cache(tmp_path: Path):
    runtime, servers = _with_stronger(tmp_path)
    assert runtime.state.reviewer is not None and runtime.state.reviewer.model_id == "bigger"
    assert "--slot-save-path" in servers[-1].command  # the main model's
    slots = servers[-1].command[servers[-1].command.index("--slot-save-path") + 1]
    assert Path(slots).is_dir()  # llama-server refuses to start without it
    runtime.stop()


def test_a_review_in_its_place_stops_the_main_model_and_starts_it_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    real = runtime_module.choose_reviewer
    monkeypatch.setattr(
        runtime_module, "choose_reviewer",
        lambda *a, **k: (c := real(*a, **k)) and c.model_copy(update={"alongside": False}),
    )  # fmt: skip
    runtime, servers = _with_stronger(tmp_path)
    main = servers[-1]
    with runtime.review_session() as helper:
        assert helper is not None and helper.model_id == "bigger"
        assert not main.running and runtime.base_url is None  # no task step meanwhile
        assert "--slot-save-path" not in servers[-1].command  # the reviewer's cache is not kept
    time.sleep(0.05)
    assert runtime.state.phase is Phase.READY and runtime.base_url is not None
    def unported(command: list[str]) -> list[str]:
        at = command.index("--port")
        return command[:at] + command[at + 2 :]

    assert servers[-1].running and unported(servers[-1].command) == unported(main.command)  # the same model again
    assert runtime.state.error is None  # an intended stop, not a crash
    runtime.stop()


def test_a_sleep_during_a_review_ends_it_first_and_the_main_model_runs_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The lid closed while a stronger model reviewed in the main one's place, both on the
    GPU: the chats hear it and stop the review; the runtime waits for its session to
    close (the reviewer stops, the main model starts again), then says it is ready. The
    main model, started after the sleep, is not started a second time."""
    import threading

    real = runtime_module.choose_reviewer
    monkeypatch.setattr(
        runtime_module, "choose_reviewer",
        lambda *a, **k: (c := real(*a, **k)) and c.model_copy(update={"alongside": False}),
    )  # fmt: skip
    runtime, servers = _with_stronger(tmp_path, "laptop_rtx4060_intel_16gb")
    assert runtime.state.model.gpu_layers > 0
    bus = runtime.bus
    opened, leave = threading.Event(), threading.Event()

    def review() -> None:
        with runtime.review_session() as helper:
            assert helper is not None
            opened.set()
            leave.wait(5)  # the review's request, hung; the chat's stop ends it

    reviewing = threading.Thread(target=review)
    reviewing.start()
    assert opened.wait(5)
    reviewer = servers[-1]
    before = len(bus.events)
    woke = threading.Thread(target=runtime._woke)
    woke.start()
    deadline = time.monotonic() + 3
    while not any(e["type"] == "model_restart" for e in bus.events[before:]) and time.monotonic() < deadline:
        time.sleep(0.01)
    assert woke.is_alive()  # it waits for the review to end
    leave.set()  # the chat stopped the task: the session closes
    reviewing.join(5)
    woke.join(5)
    assert not woke.is_alive() and not reviewer.running
    main = servers[-1]
    assert main is not reviewer and main.running and main.restarts == 0  # started once, after the sleep
    assert runtime.state.phase is Phase.READY and runtime.base_url == main.base_url
    assert [e["state"]["phase"] for e in bus.events[before:] if e["type"] == "runtime"][-1:] == ["ready"]
    runtime.stop()


def _in_place(monkeypatch: pytest.MonkeyPatch) -> None:
    real = runtime_module.choose_reviewer
    monkeypatch.setattr(
        runtime_module, "choose_reviewer",
        lambda *a, **k: (c := real(*a, **k)) and c.model_copy(update={"alongside": False}),
    )  # fmt: skip


def test_a_sleep_while_a_reviewer_in_ram_works_in_the_main_models_place_cuts_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """The main model (on the GPU) made way and holds no memory; the reviewer works in RAM,
    which keeps its contents through sleep: the review goes on, nothing starts again."""
    import threading

    _in_place(monkeypatch)
    runtime, servers = _with_stronger(tmp_path)
    monkeypatch.setattr(runtime_module, "lost_in_sleep", lambda a: a.model_id == "tiny")
    bus = runtime.bus
    with runtime.review_session() as helper:
        assert helper is not None and runtime.base_url is None  # the main model made way
        before = len(bus.events)
        woke = threading.Thread(target=runtime._woke)
        woke.start()
        woke.join(3)
        assert not woke.is_alive()  # it did not wait for the review
        assert bus.events[before:] == []
    runtime.stop()


def test_a_reviewer_stuck_in_the_driver_still_gives_the_main_model_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _in_place(monkeypatch)
    runtime, servers = _with_stronger(tmp_path)

    def stuck(timeout: float = 10.0) -> None:
        raise EngineError("the model's process did not end, even when killed (stuck in the GPU driver)")

    with pytest.raises(EngineError):
        with runtime.review_session() as helper:
            assert helper is not None
            servers[-1].stop = stuck  # the reviewer's
    main = servers[-1]
    assert main.running and runtime.state.phase is Phase.READY and runtime.base_url == main.base_url
    runtime.stop()


def test_a_main_model_stuck_in_the_driver_cannot_make_way_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """It holds the GPU's memory: no reviewer is started on top of it."""
    _in_place(monkeypatch)
    runtime, servers = _with_stronger(tmp_path)
    count = len(servers)

    def stuck(timeout: float = 10.0) -> None:
        raise EngineError("the model's process did not end, even when killed (stuck in the GPU driver)")

    servers[-1].stop = stuck
    with pytest.raises(EngineError):
        with runtime.review_session():
            pass
    assert len(servers) == count  # no reviewer started
    assert runtime.state.phase is Phase.ERROR and "did not stop" in runtime.state.error
    assert runtime.wait_idle(1)  # the runtime is free for the user's next choice


def test_no_reviewer_while_the_model_is_being_changed(tmp_path: Path):
    runtime, _ = _with_stronger(tmp_path)
    with runtime.idle():  # a worker holds the runtime
        with runtime.review_session() as helper:
            assert helper is None
    runtime.stop()


# -- in the loop --------------------------------------------------------------------------


def test_the_stronger_model_reviews_and_is_named(home: Path, tmp_path: Path):
    from contextlib import contextmanager

    entered: list[str] = []

    @contextmanager
    def session():
        entered.append("in")
        yield Helper(base_url="http://reviewer", model_id="bigger", name="Bigger 8B", quant="Q4_K_M",
                     context=16384, alongside=False)  # fmt: skip
        entered.append("out")

    chat, model = run_task(
        home, tmp_path, "Напиши admin.py.", [write(REAL), words("Готово."), words("Готово.")],
        guided=[NO_PLAN, ENDS, LIBRARY, ENDS, PASS], supervise=True, reviewer=session,
    )  # fmt: skip
    assert entered == ["in", "out"]
    assert model.hosts.count("reviewer") == 1 and "model" in model.hosts  # the review only
    note = next(m for m in chat.messages if m.kind == "supervisor")
    assert note.detail["reviewer"] == "Bigger 8B"


def test_a_reviewer_that_does_not_start_leaves_the_review_to_the_model(home: Path, tmp_path: Path):
    from contextlib import contextmanager

    @contextmanager
    def session():
        raise ReviewerError("Bigger 8B did not start: out of memory")
        yield

    chat, model = run_task(
        home, tmp_path, "Напиши admin.py.", [write(REAL), words("Готово."), words("Готово.")],
        guided=[NO_PLAN, ENDS, LIBRARY, ENDS, PASS], supervise=True, reviewer=session,
    )  # fmt: skip
    assert "reviewer" not in model.hosts
    note = next(m for m in chat.messages if m.kind == "supervisor")
    assert "out of memory" in note.detail["reviewer_failed"] and "review" in note.detail


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "project").mkdir(parents=True)
    (home / "project" / ".git").mkdir()
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home
