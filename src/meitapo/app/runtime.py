"""Model runtime: everything between "the window opened" and "ready to chat".

    detecting ──► needs_setup ──(user picks a model)──► installing ──► loading ──► ready
        │                                                                  ▲   │       │
        └──────── engine and chosen model already installed ───────────────┘   │       ▼
                                                                  measuring ◄──┘  error ◄── crash
                                                         (first run here) └──► ready

The first time a model runs on a machine, its speed is measured where the planner put
it (and on the CPU, when that could be close); then the faster placement runs
(planner/measuring.py). After the computer slept, a model on a GPU goes back to
loading and is started again (engines/sleep.py).

Blocking work (detection, downloads, loading the model) runs in a worker
thread; every state change is published to the UI as a "runtime" event.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo import __version__
from meitapo.app.events import EventBus
from meitapo.app.reviewer import Helper, Reviewer, ReviewerError
from meitapo.calibration import Calibration, CalibrationStore
from meitapo.catalog import Catalog
from meitapo.catalog.estimate import active_bytes_per_token, compute_overhead_bytes, kv_cache_bytes, weight_bytes
from meitapo.download import ProgressFn
from meitapo.engines.bench import Speeds, bench_result, measure
from meitapo.engines.devices import confirmed_profile, device_args, missing_libraries
from meitapo.engines.llamacpp import (
    EngineError,
    EngineInstall,
    Variant,
    cuda_trial_size,
    install,
    install_best,
    installed_engine,
    remove,
    set_current,
    system_libraries,
)
from meitapo.engines.sleep import SLEPT, SleepWatch, lost_in_sleep
from meitapo.engines.trial import BuildSpeed, BuildTrial, CudaOffer, TrialStore, can_try_cuda, current_speed, fastest
from meitapo.engines.server import (
    DEFAULT_HOST,
    LlamaServer,
    free_port,
    killed_for_memory,
    restore_slot,
    save_slot,
    server_command,
)
from meitapo.errors import Refusal
from meitapo.hardware import HardwareProfile, detect
from meitapo.hardware.types import Backend, GiB, Note
from meitapo.models.hub import find_quant, list_quants
from meitapo.models.apps import HF_CACHE, LMSTUDIO, Found, find_all
from meitapo.models.ollama import OllamaModel, Skipped, find_models
from meitapo.models.store import InstalledModel, ModelStore, with_installed
from meitapo.paths import data_dir
from meitapo.catalog.spec import ModelSpec
from meitapo.planner import (
    Assignment,
    NoFeasiblePlan,
    Preferences,
    ReviewerChoice,
    SpeedPreference,
    assign,
    choose_reviewer,
    plan,
    threads_for,
)
from meitapo.planner.measuring import cpu_alternative, pool_measured, pools, should_measure, worth_checking_cpu
from meitapo.planner.planner import free_for_models, raised_reserve
from meitapo.settings import ModelRef, load_settings, update_settings

log = logging.getLogger(__name__)

WATCH_INTERVAL = 2.0
MAIN_SLOT = "main.bin"  # the main model's prompt cache while it makes way for the reviewer
PROGRESS_INTERVAL = 0.25
# A first-run measurement: one short and one long run (bench.py), short enough to wait for.
MEASURE_PROMPT_TOKENS = 1024
MEASURE_GENERATE = 32


class Phase(StrEnum):
    DETECTING = "detecting"
    NEEDS_SETUP = "needs_setup"
    INSTALLING = "installing"
    LOADING = "loading"
    MEASURING = "measuring"  # the first run here: how fast it really is
    READY = "ready"
    ERROR = "error"
    STOPPED = "stopped"


class ModelChoice(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    quant: str
    name: str
    installed: bool
    recommended: bool
    size_bytes: int
    context: int
    est_decode_tps: float
    est_decode_tps_empty: float | None
    est_prefill_tps: float | None
    fits: bool = True  # False: does not fit in the memory free right now
    needed_bytes: int | None = None  # memory it needs, when it does not fit
    # Installed from: "hf", "local", or the app that keeps it ("ollama", "lmstudio", "hf-cache").
    source: str | None = None


class HardwareSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    cpu: str = ""
    ram_bytes: int = 0
    gpus: tuple[str, ...] = ()  # accelerators the planner can use
    gpu_vram_bytes: tuple[int | None, ...] = ()  # each one's own memory (None: not reported)


class DownloadProgress(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    done: int
    total: int


class ReviewerView(BaseModel):
    model_config = ConfigDict(frozen=True)

    model_id: str
    name: str
    quant: str
    alongside: bool  # beside the main model; else the main model makes way for each review
    est_decode_tps: float


class RuntimeState(BaseModel):
    model_config = ConfigDict(frozen=True)

    phase: Phase = Phase.DETECTING
    step: str = ""  # what is happening now (English; the UI words each phase itself)
    hardware: HardwareSummary = HardwareSummary()
    engine_installed: bool = False
    # Why the installed llama.cpp build is the one it is (e.g. the CUDA build could not
    # see the GPU, so the Vulkan one runs); the interface words them by code.
    engine_notes: tuple[Note, ...] = ()
    calibrated: bool = False  # the running model's speed comes from a measurement here
    choices: tuple[ModelChoice, ...] = ()
    disk_free_bytes: int | None = None
    progress: DownloadProgress | None = None
    model: Assignment | None = None
    # The speed preference the running model was planned for: when the saved one differs,
    # the interface says a restart applies it.
    speed: SpeedPreference | None = None
    share: int | None = None  # the same for the part of the machine it may use (settings.share)
    error: str | None = None
    # A known error the interface words itself (see i18n "runtime.error.*"); `error` is
    # the English text and details.
    error_code: str | None = None
    # The NVIDIA GPU runs without CUDA: trying the CUDA build is offered (engines/trial.py).
    cuda_offer: CudaOffer | None = None
    build_trial: BuildTrial | None = None  # how the last try went
    substitute: Substitute | None = None
    found_skipped: tuple[Skipped, ...] = ()  # models other apps keep that cannot run here
    # The stronger installed model that reviews the work (decision 55); None: the main
    # model reviews its own work with a fresh context.
    reviewer: ReviewerView | None = None



class Substitute(BaseModel):
    """The saved model does not fit in the memory free now; another one runs (or none
    fits). The saved choice is kept: the next start tries it again."""

    model_config = ConfigDict(frozen=True)

    wanted_id: str
    wanted_quant: str
    wanted_name: str
    needed_bytes: int | None
    free_ram_bytes: int
    free_gpu_bytes: int
    running_name: str | None  # None: no installed model fits now


class KnownError(RuntimeError):
    """An error the interface words itself, by code (i18n "runtime.error.*")."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RuntimeBusy(Refusal):
    """A download or model load is already in progress."""


def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(30.0, read=120.0), headers={"User-Agent": f"meitapo/{__version__}"})


def _measure(base_url: str, on_gpu: bool) -> Speeds:
    with httpx.Client(trust_env=False) as client:  # the local server: never through a proxy
        return measure(
            client, base_url, long_prompt_tokens=MEASURE_PROMPT_TOKENS, generate=MEASURE_GENERATE, rounds=1,
            on_gpu=on_gpu,
        )  # fmt: skip


@dataclass
class RuntimeDeps:
    """Everything the runtime touches outside itself, replaceable in tests."""

    detect: Callable[[], HardwareProfile] = detect
    store: ModelStore = field(default_factory=ModelStore)
    find_ollama: Callable[[], tuple[OllamaModel, ...]] = find_models  # the user's Ollama models
    find_apps: Callable[[], tuple[Found, ...]] = find_all  # LM Studio's and Hugging Face's cache
    calibrations: CalibrationStore = field(default_factory=CalibrationStore)
    find_engine: Callable[[], EngineInstall | None] = installed_engine
    install_engine: Callable[[httpx.Client, HardwareProfile, ProgressFn], EngineInstall] = (
        lambda client, profile, progress: install_best(client, profile, progress=progress)
    )
    http_client: Callable[[], httpx.Client] = _client
    # The model server: its command, port, log, and whether it runs at a lower priority.
    make_server: Callable[[list[str], int, Path, bool], LlamaServer] = (
        lambda command, port, log, low: LlamaServer(command, host=DEFAULT_HOST, port=port, log_path=log, low_priority=low)
    )
    measure: Callable[[str, bool], Speeds] = _measure  # a running server's speed: base URL, on a GPU
    libraries: Callable[[str], frozenset[str]] = system_libraries
    trial_size: Callable[[httpx.Client, HardwareProfile], int | None] = cuda_trial_size
    install_trial: Callable[[httpx.Client, HardwareProfile, ProgressFn], EngineInstall] = (
        lambda client, profile, progress: install(
            client, profile, Variant.CUDA, progress=progress, with_runtime=True, make_current=False
        )
    )
    set_current: Callable[[EngineInstall], None] = set_current
    remove_engine: Callable[[EngineInstall], None] = remove
    trials: TrialStore = field(default_factory=TrialStore)
    settings_path: Path | None = None
    logs_dir: Path = field(default_factory=lambda: data_dir() / "logs")
    # Where the main model's prompt cache is saved while it makes way for the reviewer.
    slots_dir: Path = field(default_factory=lambda: data_dir() / "cache" / "slots")
    sleep_watch: Callable[[], SleepWatch] = SleepWatch  # how long the computer slept


class ModelRuntime:
    def __init__(self, bus: EventBus, deps: RuntimeDeps | None = None) -> None:
        self.bus = bus
        self.deps = deps or RuntimeDeps()
        self.state = RuntimeState()
        self._lock = threading.Lock()
        self._busy = threading.Lock()  # held while a worker runs
        self._server: LlamaServer | None = None
        self._hardware: HardwareProfile | None = None  # as detected
        self._profile: HardwareProfile | None = None  # as the installed build can use it
        self._trying_cuda = False
        self._offer_lock = threading.Lock()  # the offer's check and set, against a trial starting
        self._target: ModelRef | None = None  # the model a worker downloads or starts
        self._launcher: _Launcher | None = None  # how the running main model was started
        self._reviewer: Reviewer | None = None
        self._cache_saved = False  # the main model's prompt cache waits on disk (a review)
        self._reviewing: Reviewer | None = None  # its session is open: a review runs
        self._sleeps_watched = False
        self._watches = 0  # the latest watcher's number: an older one of the same server ends

    # -- public -----------------------------------------------------------------

    @property
    def base_url(self) -> str | None:
        server = self._server
        return server.base_url if server and self.state.phase is Phase.READY else None

    def start(self) -> None:
        """Detect, plan, and launch the model if everything is installed."""
        self._spawn(self._prepare)
        if not self._sleeps_watched:
            self._sleeps_watched = True
            threading.Thread(target=self._watch_sleep, name="meitapo-sleep", daemon=True).start()

    @contextmanager
    def idle(self) -> Iterator[None]:
        """No worker runs (none downloads, starts or measures a model) while this is held:
        installed files can be removed. A worker already running: RuntimeBusy."""
        if not self._busy.acquire(blocking=False):
            raise RuntimeBusy("the model is being prepared", "model.busy")
        try:
            yield
        finally:
            self._busy.release()

    def runs(self, model_id: str, quant: str) -> bool:
        running = self.state.model
        return running is not None and (running.model_id, running.quant) == (model_id, quant)

    def uses(self, model_id: str, quant: str) -> bool:
        """The model runs, or is being downloaded or started: its files must stay."""
        if self.runs(model_id, quant):
            return True
        target = self._target
        return self._busy.locked() and target is not None and (target.id, target.quant) == (model_id, quant)

    @contextmanager
    def review_session(self) -> Iterator[Helper | None]:
        """The reviewer, running, for one review; None when the main model reviews (no
        stronger model is installed, or the model is being changed now). A reviewer that
        does not start: ReviewerError, the main model running again."""
        reviewer = self._reviewer
        if reviewer is None or self.state.phase is not Phase.READY or not self._busy.acquire(blocking=False):
            yield None
            return
        try:
            self._reviewing = reviewer
            with reviewer.session() as helper:
                yield helper
        finally:
            self._reviewing = None
            self._busy.release()

    def choose(self, model_id: str, quant: str) -> None:
        """Use this model from now on: download what is missing, then launch it."""
        self._spawn(self._install_and_launch, ModelRef(id=model_id, quant=quant))

    def try_cuda(self) -> None:
        """Download the CUDA build with its runtime, measure it against the running
        build on the main model, keep the faster one."""
        self._spawn(self._try_cuda)

    def context(self) -> int:
        """The running model's context size in tokens (0 while none runs)."""
        model = self.state.model
        return model.context if model is not None else 0

    def about(self) -> str:
        """Facts about the running model, for the model itself (see `describe_model`)."""
        return describe_model(self.state)

    def stop(self) -> None:
        server, self._server = self._server, None
        if server:
            try:
                server.stop()
            except EngineError as exc:  # Meitapo closes all the same; the process ends with its driver call
                log.warning("the model did not stop: %s", exc)
        self._reviewer = None
        self._set(phase=Phase.STOPPED, step="Stopped", model=None, speed=None, share=None, reviewer=None)

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Block until no worker is running (for tests and shutdown)."""
        acquired = self._busy.acquire(timeout=-1 if timeout is None else timeout)
        if acquired:
            self._busy.release()
        return acquired

    # -- workers ----------------------------------------------------------------

    def _spawn(self, target: Callable[..., None], *args: object) -> None:
        if not self._busy.acquire(blocking=False):
            raise RuntimeBusy("the model is already being prepared", "model.busy")

        def run() -> None:
            try:
                target(*args)
            except Exception as exc:  # shown in the UI with a retry button
                code = exc.code if isinstance(exc, KnownError) else None
                self._set(phase=Phase.ERROR, error=str(exc) or type(exc).__name__, error_code=code, progress=None)
            finally:
                self._busy.release()

        threading.Thread(target=run, name="meitapo-runtime", daemon=True).start()

    def _prepare(self) -> None:
        # A restart: the running model goes first. Detected while it runs, its own memory
        # would count as taken, and the plan would put less (or nothing) on the GPU.
        old, self._server = self._server, None
        if old:
            old.stop()
        self._set(phase=Phase.DETECTING, step="Detecting hardware", error=None, error_code=None, progress=None, model=None)
        self._hardware = self.deps.detect()
        # Models other apps keep here, used where they lie (models/ollama.py, models/apps.py).
        _, skipped = self.deps.store.sync_ollama(self.deps.find_ollama())
        others = self.deps.find_apps()
        catalog = Catalog.load_default()
        for app in (LMSTUDIO, HF_CACHE):
            _, more = self.deps.store.sync_found(app, tuple(m for m in others if m.app == app), catalog)
            skipped += more
        self._set(found_skipped=tuple(skipped))
        engine = self._usable_engine()
        profile = self._profile
        assert profile is not None
        settings = load_settings(self.deps.settings_path)
        choices = self._choices(profile)
        self._set(
            hardware=_summary(profile),
            engine_installed=engine is not None,
            calibrated=self._calibration(profile) is not None,
            choices=choices,
            disk_free_bytes=profile.disk_free_bytes,
        )
        wanted = settings.main_model
        installed = {(c.id, c.quant) for c in choices if c.installed}
        if wanted is None or (wanted.id, wanted.quant) not in installed:
            recommended = next((c for c in choices if c.recommended), None)
            wanted = ModelRef(id=recommended.id, quant=recommended.quant) if recommended else None
        substitute = None
        saved = next((c for c in choices if wanted and (c.id, c.quant) == (wanted.id, wanted.quant)), None)
        if engine is not None and saved is not None and saved.installed and not saved.fits:
            wanted, substitute = self._substitute(profile, saved, choices)
        self._set(substitute=substitute)
        self._set(build_trial=self.deps.trials.load())
        if engine is not None and wanted is not None and (wanted.id, wanted.quant) in installed:
            self._launch(wanted)  # measured on a first run: the offer can show it
        else:
            self._set(phase=Phase.NEEDS_SETUP, step="Waiting for the user to choose a model")
        self._offer_cuda(engine, wanted.id if wanted else None)

    def _substitute(
        self, profile: HardwareProfile, saved: ModelChoice, choices: tuple[ModelChoice, ...]
    ) -> tuple[ModelRef | None, Substitute]:
        """The strongest installed model that fits now, to run instead of the saved one."""
        catalog = self._catalog()
        fitting = [c for c in choices if c.installed and c.fits]
        best = max(fitting, key=lambda c: catalog.get(c.id).score, default=None)
        prefs = self._prefs()
        ram, gpu = free_for_models(profile, prefs, self._calibration(profile))
        substitute = Substitute(
            wanted_id=saved.id, wanted_quant=saved.quant, wanted_name=saved.name, needed_bytes=saved.needed_bytes,
            free_ram_bytes=ram, free_gpu_bytes=gpu, running_name=best.name if best else None,
        )  # fmt: skip
        return (ModelRef(id=best.id, quant=best.quant) if best else None), substitute

    def _install_and_launch(self, ref: ModelRef) -> None:
        self._target = ref
        self._set(substitute=None)  # the user chose
        if self._hardware is None:
            self._hardware = self.deps.detect()
        if self._usable_engine() is None:
            self._set(phase=Phase.INSTALLING, step="Installing llama.cpp", error=None, error_code=None)
            with self.deps.http_client() as client:
                engine = self.deps.install_engine(client, self._hardware, self._progress("llama.cpp"))
            self._set(engine_installed=True, engine_notes=engine.notes)
            self._usable_engine()
        profile = self._profile
        assert profile is not None
        self._set(hardware=_summary(profile), choices=self._choices(profile))
        store = self.deps.store
        if store.find(ref.id, ref.quant) is None:
            spec = self._catalog().get(ref.id)
            if not spec.gguf_repo:
                raise RuntimeError(f"{spec.name} has no download source; import its GGUF file instead")
            self._set(phase=Phase.INSTALLING, step=f"Downloading {spec.name}", error=None, error_code=None)
            with self.deps.http_client() as client:
                remote = find_quant(list_quants(client, spec.gguf_repo), ref.quant)
                if remote is None:
                    raise RuntimeError(f"{spec.gguf_repo} has no {ref.quant}")
                store.pull(client, remote, identity=spec, progress=self._progress(spec.name))
            self._set(choices=self._choices(profile))
        update_settings(lambda settings: settings.model_copy(update={"main_model": ref}), self.deps.settings_path)
        self._launch(ref)
        self._offer_cuda(self.deps.find_engine(), ref.id)

    def _launch(self, ref: ModelRef) -> None:
        self._target = ref
        profile = self._profile
        assert profile is not None
        catalog = self._catalog()
        spec = catalog.get(ref.id)
        self._set(
            phase=Phase.LOADING, step=f"Loading {spec.name}", progress=None, error=None, error_code=None, model=None,
            reviewer=None,
        )  # fmt: skip
        self._reviewer = None
        old, self._server = self._server, None
        if old:
            old.stop()
        engine = self.deps.find_engine()
        installed = self.deps.store.find(ref.id, ref.quant)
        if engine is None or installed is None:
            raise RuntimeError("llama.cpp or the model is missing; choose the model again to install it")
        prefs = self._prefs()
        launch = _Launcher(self, profile, engine, installed.path, spec, prefs.share)
        try:
            assignment = assign(profile, catalog, ref.id, ref.quant, prefs, self._calibration(profile))
        except NoFeasiblePlan as exc:
            raise KnownError("model.does_not_fit", str(exc)) from exc
        server = launch.start(assignment)
        # Measured with all of the machine only: a measurement with fewer cores would
        # calibrate it as slower than it is.
        if prefs.share == 100 and should_measure(
            self._calibration(profile), assignment, active_bytes_per_token(spec, ref.quant)
        ):
            self._set(phase=Phase.MEASURING, step=f"Measuring {spec.name} on this computer")
            measured = launch.measure(server, assignment)
            calibration = self._calibration(profile)
            planned = assign(profile, catalog, ref.id, ref.quant, prefs, calibration)
            cpu = cpu_alternative(profile, catalog, ref.id, ref.quant, prefs, calibration)
            on_gpu = assignment.gpu_layers > 0
            if measured and on_gpu and self._server is server and cpu and worth_checking_cpu(planned, cpu, calibration):
                server = launch.restart(server, cpu)
                launch.measure(server, cpu)
            if self._server is not server:
                return  # stopped meanwhile: the watcher or the user said so
            final = assign(profile, catalog, ref.id, ref.quant, prefs, self._calibration(profile))
            if launch.command(final) != launch.command(launch.running):
                server = launch.restart(server, final)
            assignment = final
            self._set(choices=self._choices(profile))
        if self._server is server:
            calibration = self._calibration(profile)
            # With part of the machine, a speed measured with all of it is an estimate.
            measured = prefs.share == 100 and all(pool_measured(calibration, pool) for pool in pools(assignment))
            self._set(
                phase=Phase.READY, step="Ready", model=assignment, calibrated=measured, speed=prefs.speed, share=prefs.share
            )
            self._plan_reviewer(profile, assignment)

    def _offer_cuda(self, engine: EngineInstall | None, model_id: str | None) -> None:
        """Offer the CUDA build when the NVIDIA GPU runs without it and it was never
        tried here. Its size is asked in the background (offline: no offer)."""
        hardware, profile = self._hardware, self._profile
        assert hardware is not None and profile is not None
        if self.deps.trials.load() is not None or not can_try_cuda(hardware, engine, self.deps.libraries(hardware.os)):
            return
        assert engine is not None

        def ask() -> None:
            with self.deps.http_client() as client:
                size = self.deps.trial_size(client, hardware)
            with self._offer_lock:  # a trial that starts meanwhile clears the offer after this, never before
                if size and not self._trying_cuda and self.deps.trials.load() is None:  # not tried meanwhile
                    current = current_speed(self._calibration(profile), engine.variant, model_id)
                    self._set(cuda_offer=CudaOffer(download_bytes=size, current=current))

        threading.Thread(target=ask, name="meitapo-cuda-offer", daemon=True).start()

    def _try_cuda(self) -> None:
        with self._offer_lock:
            self._trying_cuda = True  # from now on, no offer to try it
            self._set(cuda_offer=None)
        settings = load_settings(self.deps.settings_path)
        ref = settings.main_model
        if ref is None or self.deps.store.find(ref.id, ref.quant) is None:
            raise RuntimeError("Choose and install a model first: the builds are compared on it.")
        if self._hardware is None:
            self._hardware = self.deps.detect()
        hardware = self._hardware
        current = self.deps.find_engine()
        if current is None:
            raise RuntimeError("llama.cpp is not installed")
        self._set(phase=Phase.INSTALLING, step="Downloading CUDA", cuda_offer=None, error=None, error_code=None, model=None)
        old, self._server = self._server, None
        if old:
            old.stop()
        with self.deps.http_client() as client:
            trial = self.deps.install_trial(client, hardware, self._progress("CUDA"))
        speeds: list[BuildSpeed] = []
        if trial.sees_its_gpu:
            for engine in (current, trial):
                measured = self._measure_build(engine, ref)
                if measured is not None:
                    speeds.append(measured)
        kept = any(s.variant is trial.variant for s in speeds) and fastest(tuple(speeds)).variant is trial.variant
        if kept:
            self.deps.set_current(trial)
        else:
            self.deps.remove_engine(trial)
        missing = () if trial.sees_its_gpu else missing_libraries(trial.root, Backend.CUDA)
        record = BuildTrial(
            tried=trial.variant, tag=trial.tag, kept=kept, speeds=tuple(speeds), missing=missing, model_id=ref.id
        )
        self.deps.trials.save(record)
        self._set(build_trial=record)
        usable = self._usable_engine()
        assert self._profile is not None
        self._set(engine_installed=usable is not None, hardware=_summary(self._profile), choices=self._choices(self._profile))
        self._launch(ref)

    def _measure_build(self, engine: EngineInstall, ref: ModelRef) -> BuildSpeed | None:
        """Run the model on this build and measure it (None: it did not run)."""
        assert self._hardware is not None
        profile = confirmed_profile(self._hardware, engine.devices)
        catalog = self._catalog()
        installed = self.deps.store.find(ref.id, ref.quant)
        assert installed is not None
        # A build is measured with the whole machine, like a first run: its speed is kept
        # as this machine's, whatever part of it the user gives to models day to day.
        prefs = self._prefs().model_copy(update={"share": 100})
        try:
            a = assign(profile, catalog, ref.id, ref.quant, prefs, self._calibration(profile))
        except NoFeasiblePlan:
            return None
        self._set(phase=Phase.MEASURING, step=f"Measuring the {engine.variant} build")
        launch = _Launcher(self, profile, engine, installed.path, catalog.get(ref.id), prefs.share)
        server = launch.start(a)
        try:
            speeds = launch.measure(server, a)
        finally:
            self._server = None  # an intended stop
            server.stop()
        return BuildSpeed.of(engine.variant, speeds) if speeds else None

    def _watch_new(self, server: LlamaServer) -> None:
        """Watch this server from now on: a watcher started before ends (the same server,
        started again faster than a watcher looks, would be watched twice)."""
        self._watches += 1
        number = self._watches
        threading.Thread(target=self._watch, args=(server, number), name="meitapo-watch", daemon=True).start()

    def _watch(self, server: LlamaServer, number: int) -> None:
        """Report a crash of the model process. Killed because memory ran out, it is
        said so, and this machine keeps more RAM free from then on."""
        while self._server is server and self._watches == number:
            if not server.running:
                if self._server is server and self._watches == number:
                    self._server = None
                    self._report_stopped(server)
                return
            time.sleep(WATCH_INTERVAL)

    def _watch_sleep(self) -> None:
        """After the computer slept, a model in a GPU's memory may hang at its next step,
        its /health still fine (engines/sleep.py): it is started again (decision 70)."""
        watch = self.deps.sleep_watch()
        while self.state.phase is not Phase.STOPPED:
            time.sleep(WATCH_INTERVAL)
            if watch.slept() >= SLEPT:
                try:
                    self._woke()
                except Exception:  # the watch goes on; the next sleep is handled again
                    log.exception("starting the model again after a sleep failed")

    def _woke(self) -> None:
        """The chats hear it first ("model_restart"): the task that talks to a model that
        may hang stops, a review with it (its reviewer stops, and the main model runs again
        if it made way). Then the main model starts again on the same port, so an address a
        long check holds stays good; not when it was started after the sleep (by the
        review's end) or replaced meanwhile. The chats hear the end ("model_restarted"),
        whatever happened: a task waits for that, not for any "ready"."""
        launch, main, reviewing = self._launcher, self._server, self._reviewing
        main_on_gpu = launch is not None and launch.running is not None and lost_in_sleep(launch.running)
        review_on_gpu = reviewing is not None and lost_in_sleep(reviewing.choice.assignment)
        # A main model that made way for a review holds no memory: it starts afresh after it.
        if not ((main is not None and main_on_gpu) or review_on_gpu):
            return  # nothing a sleep could lose
        self.bus.publish("model_restart", why="slept")
        try:
            with self._busy:  # a worker or a review ends first
                if main is not None and main_on_gpu and self._server is main:
                    self._set(phase=Phase.LOADING, step="Starting the model again: the computer slept")
                    self._server = None  # an intended stop: its watcher ends quietly
                    try:
                        main.restart()
                    except Exception as exc:  # any failure is said: never "loading" for good
                        self._set(
                            phase=Phase.ERROR, model=None,
                            error=f"The model did not start again after the computer slept: {exc}",
                        )  # fmt: skip
                        return
                    self._server = main
                    self._watch_new(main)
                if self._server is not None:
                    self._set(phase=Phase.READY, step="Ready")
        finally:
            self.bus.publish("model_restarted")

    def _report_stopped(self, server: LlamaServer) -> None:
        if killed_for_memory(server.exit_code):
            reserve = self._remember_out_of_memory()
            self._set(
                phase=Phase.ERROR, model=None, error_code="model.out_of_memory",
                error=(
                    "The system stopped the model: memory ran out. From now on "
                    f"{reserve / GiB:.1f} GiB of RAM is kept free for other programs; "
                    "start the model again (it may pick a shorter context or a smaller model)."
                ),
            )  # fmt: skip
        else:
            self._set(
                phase=Phase.ERROR,
                model=None,
                error=f"The model process stopped unexpectedly.\n{server.log_tail(8)}",
            )

    # -- helpers ----------------------------------------------------------------

    def _usable_engine(self) -> EngineInstall | None:
        """The installed build, if it can use the GPU it was installed for; sets the
        profile the planner works with to what that build can see. A GPU build that
        sees no GPU counts as missing, so setup installs one that does."""
        assert self._hardware is not None
        engine = self.deps.find_engine()
        if engine is not None and not engine.sees_its_gpu:
            engine = None
        self._profile = confirmed_profile(self._hardware, engine.devices if engine else None)
        if engine is not None:
            self._set(engine_notes=engine.notes)
        return engine

    def _remember_out_of_memory(self) -> int:
        """Keep more RAM free on this machine from now on; returns the new reserve."""
        profile = self._profile
        if profile is None:
            return 0
        reserve = raised_reserve(profile, self._calibration(profile))
        self.deps.calibrations.set_ram_reserve(profile, reserve)
        return reserve

    def judging(self) -> tuple[HardwareProfile, Preferences, Calibration | None] | None:
        """What the model store judges models by: this machine (as the running build sees
        it), the user's preferences, its measurements. None before the hardware is known."""
        profile = self._profile
        if profile is None:
            return None
        return profile, self._prefs(), self._calibration(profile)

    def refresh_choices(self) -> None:
        """The models to choose from again, after the store installed or removed one (and
        the reviewer: a stronger model may be there now, or gone)."""
        profile = self._profile
        if profile is not None:
            self._set(choices=self._choices(profile))
            launch = self._launcher
            if launch is not None and launch.running is not None and self.state.phase is Phase.READY:
                self._plan_reviewer(profile, launch.running)

    # -- the reviewer (decision 55) ------------------------------------------------------

    def _plan_reviewer(self, profile: HardwareProfile, main: Assignment) -> None:
        installed = {(m.id, m.quant) for m in self.deps.store.list()}
        try:
            choice = choose_reviewer(profile, self._catalog(), main, installed, self._prefs(), self._calibration(profile))
        except (KeyError, NoFeasiblePlan):
            choice = None
        if choice is None:
            self._reviewer = None
            self._set(reviewer=None)
            return
        a = choice.assignment
        self._reviewer = Reviewer(choice, self._reviewer_server, _MainModel(self))
        self._set(reviewer=ReviewerView(
            model_id=a.model_id, name=a.model_name, quant=a.quant, alongside=choice.alongside,
            est_decode_tps=a.est_decode_tps,
        ))  # fmt: skip

    def _reviewer_server(self, choice: ReviewerChoice) -> LlamaServer:
        profile, engine = self._profile, self.deps.find_engine()
        a = choice.assignment
        installed = self.deps.store.find(a.model_id, a.quant)
        if profile is None or engine is None or installed is None:
            raise ReviewerError(f"{a.model_name} {a.quant} is not installed any more")
        launch = _Launcher(self, profile, engine, installed.path, self._catalog().get(a.model_id), self._prefs().share)
        port = free_port()
        return self.deps.make_server(
            launch.command(a, port, slots=False), port, self.deps.logs_dir / f"llama-server-{a.model_id}.log",
            launch.share < 100,
        )  # fmt: skip

    def _pause_main(self) -> None:
        server, launch = self._server, self._launcher
        if server is None or launch is None or launch.running is None:
            raise ReviewerError("the main model is not running")
        self.deps.slots_dir.mkdir(parents=True, exist_ok=True)
        self._cache_saved = save_slot(server.base_url, MAIN_SLOT)
        self._server = None  # an intended stop: the watcher stays quiet; base_url is None meanwhile
        try:
            server.stop()
        except EngineError as exc:  # stuck: it holds the GPU's memory, so no model can start
            self._set(phase=Phase.ERROR, model=None, error=f"the main model did not stop: {exc}", progress=None)
            raise

    def _resume_main(self) -> None:
        launch = self._launcher
        assert launch is not None and launch.running is not None
        try:
            server = launch.start(launch.running)
        except Exception as exc:
            self._set(phase=Phase.ERROR, model=None, error=f"the main model did not start again: {exc}", progress=None)
            raise
        if self._cache_saved:
            restore_slot(server.base_url, MAIN_SLOT)  # failed: the next prompt is read in full
            (self.deps.slots_dir / MAIN_SLOT).unlink(missing_ok=True)
            self._cache_saved = False

    def _prefs(self) -> Preferences:
        settings = load_settings(self.deps.settings_path)
        return Preferences(speed=settings.speed, share=settings.share)

    def _catalog(self) -> Catalog:
        return with_installed(Catalog.load_default(), self.deps.store.list())

    def _calibration(self, profile: HardwareProfile) -> Calibration | None:
        return self.deps.calibrations.load(profile)

    def _choices(self, profile: HardwareProfile) -> tuple[ModelChoice, ...]:
        """The recommended main model first, then installed models that can be main."""
        catalog = self._catalog()
        calibration = self._calibration(profile)
        prefs = self._prefs()
        stored = {(m.id, m.quant): m for m in self.deps.store.list()}
        installed = set(stored)
        try:
            main = plan(profile, catalog, prefs, calibration, frozenset(installed)).main
            recommended: tuple[str, str] | None = (main.model_id, main.quant)
        except NoFeasiblePlan:
            recommended = None
        candidates = [recommended] if recommended else []
        candidates += [(m.id, m.quant) for m in self.deps.store.list() if "main" in m.spec.roles]
        choices: list[ModelChoice] = []
        for model_id, quant in dict.fromkeys(candidates):  # keeps order, drops repeats
            spec = catalog.get(model_id)
            try:
                a = assign(profile, catalog, model_id, quant, prefs, calibration)
            except NoFeasiblePlan:
                # Installed but too big for the memory free now: show it, greyed out.
                needed = (
                    weight_bytes(spec, quant)
                    + kv_cache_bytes(spec, "q8_0", prefs.min_context)
                    + compute_overhead_bytes(spec, quant)
                )
                choices.append(
                    ModelChoice(
                        id=model_id, quant=quant, name=spec.name, installed=(model_id, quant) in installed,
                        recommended=False, size_bytes=weight_bytes(spec, quant), context=0, est_decode_tps=0,
                        est_decode_tps_empty=None, est_prefill_tps=None, fits=False, needed_bytes=needed,
                        source=_source(stored.get((model_id, quant))),
                    )
                )  # fmt: skip
                continue
            choices.append(
                ModelChoice(
                    id=model_id,
                    quant=quant,
                    name=spec.name,
                    installed=(model_id, quant) in installed,
                    recommended=(model_id, quant) == recommended,
                    size_bytes=weight_bytes(spec, quant),
                    context=a.context,
                    est_decode_tps=a.est_decode_tps,
                    est_decode_tps_empty=a.est_decode_tps_empty,
                    est_prefill_tps=a.est_prefill_tps,
                    source=_source(stored.get((model_id, quant))),
                )
            )
        return tuple(choices)

    def _progress(self, label: str) -> ProgressFn:
        last = 0.0

        def report(done: int, total: int) -> None:
            nonlocal last
            now = time.monotonic()
            if now - last >= PROGRESS_INTERVAL or done >= total:
                last = now
                self._set(progress=DownloadProgress(label=label, done=done, total=total))

        report(0, 0)
        return report

    def _set(self, **changes: object) -> None:
        with self._lock:
            self.state = self.state.model_copy(update=changes)
            state = self.state
        self.bus.publish("runtime", state=state.model_dump(mode="json"))


class _Launcher:
    """Starts one model on the installed build, and measures it (first runs)."""

    def __init__(
        self, runtime: ModelRuntime, profile: HardwareProfile, engine: EngineInstall, model_path: Path, spec: ModelSpec,
        share: int = 100,
    ) -> None:  # fmt: skip
        self.runtime, self.profile, self.engine, self.model_path, self.spec = runtime, profile, engine, model_path, spec
        self.share = share  # the part of the machine it may use: its threads and priority
        self.running: Assignment | None = None

    def command(self, a: Assignment | None, port: int = 0, slots: bool = True) -> list[str]:
        """`slots`: its prompt cache may be saved (the main model, for a review)."""
        if a is None:
            return []
        calibration = self.runtime._calibration(self.profile)
        flags = calibration.flags_for(a.placement.value, a.kv_cache_type) if calibration else None
        if flags is not None and flags.threads_batch and self.share < 100:
            # prompts use the same part of the cores as generation
            cap = threads_for(self.profile.cpu.logical_cores, self.share)
            flags = flags.model_copy(update={"threads_batch": min(flags.threads_batch, cap)})
        return server_command(
            self.engine.server, self.model_path, a,
            threads=threads_for(self.profile.cpu.physical_cores, self.share), port=port, webui=False,
            flags=flags,
            sampling=self.spec.sampling,
            device=device_args(self.profile, self.engine.devices, a.backend, a.gpu_layers > 0),
            slot_dir=self.runtime.deps.slots_dir if slots else None,
        )  # fmt: skip

    def start(self, a: Assignment) -> LlamaServer:
        runtime = self.runtime
        runtime.deps.slots_dir.mkdir(parents=True, exist_ok=True)  # llama-server refuses a missing one
        port = free_port()
        server = runtime.deps.make_server(
            self.command(a, port), port, runtime.deps.logs_dir / f"llama-server-{a.model_id}.log", self.share < 100
        )
        server.start()
        runtime._server = server
        runtime._launcher = self
        self.running = a
        runtime._watch_new(server)
        return server

    def restart(self, server: LlamaServer, a: Assignment) -> LlamaServer:
        """Stop this server (its memory is needed) and start the model as `a`."""
        self.runtime._server = None  # an intended stop: the watcher stays quiet
        server.stop()
        return self.start(a)

    def measure(self, server: LlamaServer, a: Assignment) -> Speeds | None:
        """Measure the running server and keep the result. A failed measurement only
        means the plan keeps its estimates; a server that died says why (watcher)."""
        try:
            speeds = self.runtime.deps.measure(server.base_url, a.gpu_layers > 0)
        except (httpx.HTTPError, KeyError, ValueError):
            return None
        if self.share == 100:  # with fewer cores it would calibrate the machine as slower
            result = bench_result(self.spec, a, speeds, threads=self.profile.cpu.physical_cores)
            self.runtime.deps.calibrations.add(self.profile, result)
        return speeds


_BACKEND_NAMES = {"cuda": "CUDA", "vulkan": "Vulkan", "metal": "Metal", "rocm": "ROCm"}


def describe_model(state: RuntimeState) -> str:
    """What the model is, where it runs and how fast, and why it is this one: facts only
    the app knows, which users ask the model about ("why are you so fast now?"). A model
    that does not know them makes something up or repeats an old answer."""
    m = state.model
    if m is None or state.phase is not Phase.READY:
        return ""
    gpu = state.hardware.gpus[0] if state.hardware.gpus else "the GPU"
    backend = _BACKEND_NAMES.get(m.backend.value, m.backend.value) if m.backend else ""
    cpu = state.hardware.cpu or "the processor"
    where = {
        "gpu": f"on the graphics card ({gpu}, through {backend})",
        "split": f"partly on the graphics card ({gpu}, through {backend}) and partly on the processor ({cpu})",
        "cpu": f"on the processor ({cpu})",
    }[m.placement.value]
    tps = m.est_decode_tps_empty or m.est_decode_tps
    how = "measured on this computer" if state.calibrated else "estimated"
    text = (
        f"About you: you are the model {m.model_name} ({m.quant}), run by Meitapo on this computer, not in the "
        f"cloud: {where}, writing about {tps:.0f} tokens per second ({how})."
    )
    substitute = state.substitute
    if substitute is not None and substitute.running_name:
        text += (
            f" The user chose {substitute.wanted_name}, but it does not fit in the memory free now, so you run "
            "instead until there is room."
        )
    return text


def _summary(profile: HardwareProfile) -> HardwareSummary:
    shown = [g for g in profile.gpus if g.usable and (not g.integrated or profile.unified_memory)]
    return HardwareSummary(
        cpu=profile.cpu.name, ram_bytes=profile.memory.total_bytes, gpus=tuple(g.name for g in shown),
        # Unified memory is the RAM itself: no memory of its own to show.
        gpu_vram_bytes=tuple(None if profile.unified_memory else g.vram_bytes for g in shown),
    )  # fmt: skip


def _source(model: InstalledModel | None) -> str | None:
    """Where an installed model came from: "hf:org/repo" -> "hf"."""
    return model.source.split(":", 1)[0] if model else None


class _MainModel:
    """The runtime's main model as the reviewer sees it (`MainServer`)."""

    def __init__(self, runtime: ModelRuntime) -> None:
        self._runtime = runtime

    def pause(self) -> None:
        self._runtime._pause_main()

    def resume(self) -> None:
        self._runtime._resume_main()
