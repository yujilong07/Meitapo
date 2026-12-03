"""Model runtime: everything between "the window opened" and "ready to chat".

    detecting ──► needs_setup ──(user picks a model)──► installing ──► loading ──► ready
        │                                                                  ▲          │
        └──────── engine and chosen model already installed ───────────────┘          ▼
                                                                         error ◄── crash

Blocking work (detection, downloads, loading the model) runs in a worker
thread; every state change is published to the UI as a "runtime" event.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo import __version__
from meitapo.app.events import EventBus
from meitapo.calibration import Calibration, CalibrationStore
from meitapo.catalog import Catalog
from meitapo.catalog.estimate import compute_overhead_bytes, kv_bytes_per_token, weight_bytes
from meitapo.download import ProgressFn
from meitapo.engines.devices import confirmed_profile, device_args
from meitapo.engines.llamacpp import EngineInstall, install_best, installed_engine
from meitapo.engines.server import DEFAULT_HOST, LlamaServer, free_port, killed_for_memory, server_command
from meitapo.hardware import HardwareProfile, detect
from meitapo.hardware.types import GiB, Note
from meitapo.models.hub import find_quant, list_quants
from meitapo.models.store import ModelStore, with_installed
from meitapo.paths import data_dir
from meitapo.planner import Assignment, NoFeasiblePlan, Preferences, assign, plan
from meitapo.planner.planner import raised_reserve
from meitapo.settings import ModelRef, load_settings, save_settings

WATCH_INTERVAL = 2.0
PROGRESS_INTERVAL = 0.25


class Phase(StrEnum):
    DETECTING = "detecting"
    NEEDS_SETUP = "needs_setup"
    INSTALLING = "installing"
    LOADING = "loading"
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


class HardwareSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    cpu: str = ""
    ram_bytes: int = 0
    gpus: tuple[str, ...] = ()  # accelerators the planner can use


class DownloadProgress(BaseModel):
    model_config = ConfigDict(frozen=True)

    label: str
    done: int
    total: int


class RuntimeState(BaseModel):
    model_config = ConfigDict(frozen=True)

    phase: Phase = Phase.DETECTING
    step: str = ""  # what is happening now (English; the UI words each phase itself)
    hardware: HardwareSummary = HardwareSummary()
    engine_installed: bool = False
    # Why the installed llama.cpp build is the one it is (e.g. the CUDA build could not
    # see the GPU, so the Vulkan one runs); the interface words them by code.
    engine_notes: tuple[Note, ...] = ()
    calibrated: bool = False
    choices: tuple[ModelChoice, ...] = ()
    disk_free_bytes: int | None = None
    progress: DownloadProgress | None = None
    model: Assignment | None = None
    error: str | None = None
    # A known error the interface words itself (see i18n "runtime.error.*"); `error` is
    # the English text and details.
    error_code: str | None = None


class RuntimeBusy(RuntimeError):
    """A download or model load is already in progress."""


def _client() -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(30.0, read=120.0), headers={"User-Agent": f"meitapo/{__version__}"})


@dataclass
class RuntimeDeps:
    """Everything the runtime touches outside itself, replaceable in tests."""

    detect: Callable[[], HardwareProfile] = detect
    store: ModelStore = field(default_factory=ModelStore)
    calibrations: CalibrationStore = field(default_factory=CalibrationStore)
    find_engine: Callable[[], EngineInstall | None] = installed_engine
    install_engine: Callable[[httpx.Client, HardwareProfile, ProgressFn], EngineInstall] = (
        lambda client, profile, progress: install_best(client, profile, progress=progress)
    )
    http_client: Callable[[], httpx.Client] = _client
    make_server: Callable[[list[str], int, Path], LlamaServer] = (
        lambda command, port, log: LlamaServer(command, host=DEFAULT_HOST, port=port, log_path=log)
    )
    settings_path: Path | None = None
    logs_dir: Path = field(default_factory=lambda: data_dir() / "logs")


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

    # -- public -----------------------------------------------------------------

    @property
    def base_url(self) -> str | None:
        server = self._server
        return server.base_url if server and self.state.phase is Phase.READY else None

    def start(self) -> None:
        """Detect, plan, and launch the model if everything is installed."""
        self._spawn(self._prepare)

    def choose(self, model_id: str, quant: str) -> None:
        """Use this model from now on: download what is missing, then launch it."""
        self._spawn(self._install_and_launch, ModelRef(id=model_id, quant=quant))

    def stop(self) -> None:
        server, self._server = self._server, None
        if server:
            server.stop()
        self._set(phase=Phase.STOPPED, step="Stopped", model=None)

    def wait_idle(self, timeout: float | None = None) -> bool:
        """Block until no worker is running (for tests and shutdown)."""
        acquired = self._busy.acquire(timeout=-1 if timeout is None else timeout)
        if acquired:
            self._busy.release()
        return acquired

    # -- workers ----------------------------------------------------------------

    def _spawn(self, target: Callable[..., None], *args: object) -> None:
        if not self._busy.acquire(blocking=False):
            raise RuntimeBusy("the model is already being prepared")

        def run() -> None:
            try:
                target(*args)
            except Exception as exc:  # shown in the UI with a retry button
                self._set(phase=Phase.ERROR, error=str(exc) or type(exc).__name__, error_code=None, progress=None)
            finally:
                self._busy.release()

        threading.Thread(target=run, name="meitapo-runtime", daemon=True).start()

    def _prepare(self) -> None:
        self._set(phase=Phase.DETECTING, step="Detecting hardware", error=None, error_code=None, progress=None)
        self._hardware = self.deps.detect()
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
        if engine is not None and wanted is not None and (wanted.id, wanted.quant) in installed:
            self._launch(wanted)
        else:
            self._set(phase=Phase.NEEDS_SETUP, step="Waiting for the user to choose a model")

    def _install_and_launch(self, ref: ModelRef) -> None:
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
        settings = load_settings(self.deps.settings_path)
        save_settings(settings.model_copy(update={"main_model": ref}), self.deps.settings_path)
        self._launch(ref)

    def _launch(self, ref: ModelRef) -> None:
        profile = self._profile
        assert profile is not None
        catalog = self._catalog()
        name = catalog.get(ref.id).name
        self._set(phase=Phase.LOADING, step=f"Loading {name}", progress=None, error=None, error_code=None, model=None)
        old, self._server = self._server, None
        if old:
            old.stop()
        engine = self.deps.find_engine()
        installed = self.deps.store.find(ref.id, ref.quant)
        if engine is None or installed is None:
            raise RuntimeError("llama.cpp or the model is missing; choose the model again to install it")
        settings = load_settings(self.deps.settings_path)
        prefs = Preferences(speed=settings.speed)
        calibration = self._calibration(profile)
        assignment = assign(profile, catalog, ref.id, ref.quant, prefs, calibration)
        port = free_port()
        flags = calibration.flags_for(assignment.placement.value, assignment.kv_cache_type) if calibration else None
        command = server_command(
            engine.server, installed.path, assignment,
            threads=profile.cpu.physical_cores, port=port, webui=False, flags=flags,
            sampling=catalog.get(ref.id).sampling,
            device=device_args(profile, engine.devices, assignment.backend, assignment.gpu_layers > 0),
        )  # fmt: skip
        server = self.deps.make_server(command, port, self.deps.logs_dir / f"llama-server-{ref.id}.log")
        server.start()
        self._server = server
        self._set(phase=Phase.READY, step="Ready", model=assignment)
        threading.Thread(target=self._watch, args=(server,), name="meitapo-watch", daemon=True).start()

    def _watch(self, server: LlamaServer) -> None:
        """Report a crash of the model process. Killed because memory ran out, it is
        said so, and this machine keeps more RAM free from then on."""
        while self._server is server:
            if not server.running:
                if self._server is server:
                    self._server = None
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
                return
            time.sleep(WATCH_INTERVAL)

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

    def _catalog(self) -> Catalog:
        return with_installed(Catalog.load_default(), self.deps.store.list())

    def _calibration(self, profile: HardwareProfile) -> Calibration | None:
        return self.deps.calibrations.load(profile)

    def _choices(self, profile: HardwareProfile) -> tuple[ModelChoice, ...]:
        """The recommended main model first, then installed models that can be main."""
        catalog = self._catalog()
        calibration = self._calibration(profile)
        prefs = Preferences(speed=load_settings(self.deps.settings_path).speed)
        installed = {(m.id, m.quant) for m in self.deps.store.list()}
        try:
            main = plan(profile, catalog, prefs, calibration).main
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
                    + int(kv_bytes_per_token(spec, "q8_0") * prefs.min_context)
                    + compute_overhead_bytes(spec, quant)
                )
                choices.append(
                    ModelChoice(
                        id=model_id, quant=quant, name=spec.name, installed=(model_id, quant) in installed,
                        recommended=False, size_bytes=weight_bytes(spec, quant), context=0, est_decode_tps=0,
                        est_decode_tps_empty=None, est_prefill_tps=None, fits=False, needed_bytes=needed,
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


def _summary(profile: HardwareProfile) -> HardwareSummary:
    gpus = tuple(g.name for g in profile.gpus if g.usable and (not g.integrated or profile.unified_memory))
    return HardwareSummary(cpu=profile.cpu.name, ram_bytes=profile.memory.total_bytes, gpus=gpus)
