"""Decide which models to run, where, and how, on a given machine.

`plan()` is pure — (HardwareProfile, Catalog, Preferences) -> RuntimePlan,
no I/O — so it can be tested against profiles of hardware we do not own.

Decisions, in order:
1. Main model: the best-scoring (model, quant, context, KV-cache type) that
   fits in free memory and reaches the speed target, with context up to the
   preferred size. Each option is placed fully on the accelerator, split by
   layers between accelerator and CPU, or on the CPU — whichever is fastest.
2. The main model's context grows to what agent work needs (`agent_context`) when that
   costs little speed, within the memory set aside for models. Before the helpers: a
   guard or reviewer alongside is worth less than room for the work itself.
3. Guard: a small model loaded alongside, if memory and speed allow;
   otherwise the main model judges risky actions, or only rules do.
4. Reviewer: a model of another family loaded alongside, if one fits and is
   strong enough; otherwise the main model with a fresh context.
5. Past `agent_context`, memory left after the helpers grows the context, up to the
   model's own maximum (its file's header) or the user's limit, when that costs no
   speed: no layer leaves the GPU, and generating with the whole context in use keeps
   half the speed. RAM only within the share set aside for models.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from meitapo.calibration import Calibration
from meitapo.catalog import Catalog
from meitapo.catalog.estimate import (
    BASE_COMPUTE_BYTES,
    HOST_OVERHEAD_BYTES,
    active_bytes_per_token,
    expert_bytes,
    compute_overhead_bytes,
    gpu_read_share,
    gpu_weight_bytes,
    host_weight_bytes,
    kv_cache_bytes,
    layer_parts,
    kv_read_bytes,
    model_quant_quality,
    ram_weight_bytes,
    weight_bytes,
)
from meitapo.catalog.quant import KV_QUALITY, KV_TYPES
from meitapo.catalog.spec import ModelSpec
from meitapo.hardware.types import Backend, GiB, HardwareProfile, MiB, Note
from meitapo.planner.speed import WORKING_CONTEXT, PoolSpeed, cpu_speed, gpu_speed


class Placement(StrEnum):
    GPU = "gpu"  # every layer on the accelerator
    # Some layers on the accelerator, the rest on the CPU; or (MoE, `cpu_expert_layers`)
    # every layer on the accelerator but the experts of the first few.
    SPLIT = "split"
    CPU = "cpu"


class GuardMode(StrEnum):
    RULES = "rules"  # deterministic rules only; unclear actions go to the user
    SHARED = "shared"  # the main model also judges risky actions
    DEDICATED = "dedicated"  # a separate small model, loaded alongside


class ReviewerMode(StrEnum):
    SAME_MODEL = "same-model"  # main model, fresh context (delegatus-style)
    CROSS_MODEL = "cross-model"  # a different model family, loaded alongside


class SpeedPreference(StrEnum):
    FAST = "fast"
    BALANCED = "balanced"
    QUALITY = "quality"


# Minimum estimated generation speed (tokens/s) for the main model.
SPEED_TARGET_TPS = {
    SpeedPreference.FAST: 12.0,
    SpeedPreference.BALANCED: 8.0,
    SpeedPreference.QUALITY: 3.0,
}
# When nothing reaches the target, accept down to this before giving up.
SPEED_FLOOR_TPS = 2.0
# Speed keeps earning a small bonus up to this multiple of the target, so a
# slightly better quant never wins by pushing layers off the GPU.
SPEED_COMFORT_MULTIPLIER = 3.0
# The agent context is worth this much generation speed (32K for 16K on an 8 GB GPU with
# Gemma 4 12B: one layer moves to the CPU, ~10% slower).
AGENT_CONTEXT_COST = 0.85
# A download is recommended over an installed model only when it is this much stronger.
DOWNLOAD_GAIN = 1.25
# Past the agent context, the context grows only while generating with all of it in use
# keeps this share of the speed at the working context, or a comfortable speed (the
# history fills it before it is shortened). A trade-off, not a size: each machine's
# bandwidths and each model's cache layout decide how long that is.
FULL_CONTEXT_SPEED = 0.5

GUARD_CONTEXT = 4_096
GUARD_WORKING_CONTEXT = 1_024  # the guard reads one proposed action, not the whole task
GUARD_MIN_TPS = 15.0  # the guard runs before every risky action, so it must be quick
SHARED_GUARD_MIN_TPS = 10.0  # main model is fast enough to double as the guard
REVIEWER_MIN_CONTEXT = 8_192
REVIEWER_MIN_RELATIVE_SCORE = 0.6  # a much weaker reviewer adds noise, not signal
# The reviewer of the work (`choose_reviewer`): only a clearly stronger model is worth a
# second model (a model as strong as the author repeats its judgement, and Qwen3 1.7B
# reviewing itself invented findings). A review runs once or twice per task, so the
# "quality" speed is fast enough for it.
REVIEWER_MIN_GAIN = 1.5
REVIEWER_MIN_TPS = 3.0

_BACKEND_PRIORITY = (Backend.CUDA, Backend.ROCM, Backend.METAL, Backend.VULKAN)


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Preferences(_Frozen):
    speed: SpeedPreference = SpeedPreference.BALANCED
    preferred_context: int = 16_384
    min_context: int = 8_192  # system prompt + tool schemas alone take ~2K tokens
    # What a task over a project needs: a spec, the files it reads and writes, its steps.
    # At 16K a whole-project spec (DeskFlow) left ~5K for the work and the history had to
    # be shortened every few steps. Taken when it costs at most AGENT_CONTEXT_COST of speed.
    agent_context: int = 32_768
    # The longest context the main model gets; None: the model's own maximum (its header).
    max_context: int | None = None
    ram_reserve_bytes: int | None = None  # RAM kept for everything else; None: `ram_reserve`
    gpu_reserve_bytes: int = 512 * MiB  # per GPU, for the desktop and driver
    # The part of the machine models may use, in percent (one of SHARES): of RAM, of each
    # GPU's memory and of the CPU cores (`threads_for`). The user's choice (settings).
    share: int = 100


class Assignment(_Frozen):
    """One model loaded with concrete settings."""

    model_id: str
    model_name: str
    quant: str
    placement: Placement
    backend: Backend | None
    gpu_layers: int
    total_layers: int
    # MoE: the first this many layers keep their expert weights on the CPU (llama.cpp
    # --n-cpu-moe), all else on the accelerator: a token reads only a few experts, so
    # this is far faster than leaving whole layers on the CPU.
    cpu_expert_layers: int = 0
    context: int
    kv_cache_type: str
    gpu_bytes: int
    cpu_bytes: int
    est_decode_tps: float  # generation speed at the role's working context (see speed.py)
    est_decode_tps_empty: float | None = None  # generation speed with (almost) no context yet
    est_prefill_tps: float | None = None  # prompt processing speed; None = unknown (unmeasured GPU)


class RuntimePlan(_Frozen):
    main: Assignment
    guard_mode: GuardMode
    reviewer_mode: ReviewerMode
    guard: Assignment | None = None
    reviewer: Assignment | None = None
    # What the main model would be under the other speed preferences.
    alternatives: dict[SpeedPreference, Assignment] = {}
    ram_budget_bytes: int
    gpu_budget_bytes: int
    notes: tuple[Note, ...] = ()


class ReviewerChoice(_Frozen):
    """The model that reviews the main model's work, and how it runs."""

    assignment: Assignment
    # True: it fits in the memory the main model leaves, and starts beside it. False: it
    # runs alone, so the main model makes way for the review (and comes back after it).
    alongside: bool


class NoFeasiblePlan(Exception):
    """Nothing in the catalog runs on this machine."""


# --------------------------------------------------------------------------


def plan(
    profile: HardwareProfile,
    catalog: Catalog,
    prefs: Preferences | None = None,
    calibration: Calibration | None = None,
    installed: frozenset[tuple[str, str]] = frozenset(),
) -> RuntimePlan:
    """`installed`: (model id, quantisation) the user has; one of them is kept over a
    download that is not DOWNLOAD_GAIN times as strong (`_keep_installed`)."""
    prefs = prefs or Preferences()
    notes: list[Note] = []
    budget = _budget(profile, prefs, notes, calibration)
    ram_budget, gpu_budget = budget.ram, budget.gpu

    main, reached_target = _choose_main(catalog, budget, prefs, prefs.speed, installed)
    if main is not None and not reached_target:
        notes.append(
            Note(
                code="main.below_speed_target",
                message=(
                    f"No model reaches {SPEED_TARGET_TPS[prefs.speed]:g} tok/s here; "
                    f"using the fastest option, ~{main.assignment.est_decode_tps:.1f} tok/s."
                ),
            )
        )
    if main is None:
        gpu_part = f" and {_gib(budget.gpu)} of GPU memory" if budget.has_gpu else ""
        raise NoFeasiblePlan(
            f"No catalog model fits in {_gib(budget.ram)} of free RAM{gpu_part} "
            f"at {SPEED_FLOOR_TPS:g}+ tok/s. Close other programs or add memory."
        )
    alternatives = _alternatives(catalog, budget, prefs, main)
    budget.take(main.assignment)
    # The context the work needs comes before the helpers (seen: Gemma 4 31B on a 24 GB
    # GPU kept 16K, about 5K for the work, so that a guard fitted alongside).
    working = _grow_context(main.model, main.assignment, budget, prefs, taken=True, top=prefs.agent_context)
    main = replace(main, assignment=working)

    role_notes: list[Note] = []
    guard_mode, guard = _plan_guard(catalog, budget, main, role_notes)
    reviewer_mode, reviewer = _plan_reviewer(catalog, budget, prefs, main, role_notes)
    main_final = _grow_context(main.model, main.assignment, budget, prefs, taken=True)

    notes.append(
        Note(
            code="main.choice",
            message=(
                f"Main model: {main_final.model_name} {main_final.quant} "
                f"({main_final.placement.value}, context {main_final.context}), "
                f"~{main_final.est_decode_tps:.1f} tok/s with {WORKING_CONTEXT} tokens of context."
            ),
        )
    )
    notes.extend(role_notes)
    _check_disk(profile, catalog, [main_final, guard, reviewer], notes)
    notes.append(_speed_source_note(calibration))
    return RuntimePlan(
        main=main_final,
        guard_mode=guard_mode,
        reviewer_mode=reviewer_mode,
        guard=guard,
        reviewer=reviewer,
        alternatives=alternatives,
        ram_budget_bytes=ram_budget,
        gpu_budget_bytes=gpu_budget,
        notes=tuple(notes),
    )


def assign(
    profile: HardwareProfile,
    catalog: Catalog,
    model_id: str,
    quant: str,
    prefs: Preferences | None = None,
    calibration: Calibration | None = None,
) -> Assignment:
    """Settings for running one chosen model alone: its best placement at the preferred
    context, which then grows as the plan's main model does (`_grow_context`). Starting
    from the longest context instead let one that moved layers to the CPU win a tie
    whenever both speeds were past the comfortable one."""
    prefs = prefs or Preferences()
    model = catalog.get(model_id)
    if quant not in model.quants:
        raise NoFeasiblePlan(f"{model_id} has no quant {quant} (known: {', '.join(model.quants)})")
    budget = _budget(profile, prefs, [], calibration)
    options = _candidates(
        [model.model_copy(update={"quants": (quant,)})],
        budget,
        top_context=_limit(prefs.preferred_context, prefs),
        min_context=min(prefs.min_context, 2_048),
        preferred_context=prefs.preferred_context,
        speed_target=SPEED_TARGET_TPS[prefs.speed],
    )
    best = _best(options, 0.0)
    if best is None:
        raise NoFeasiblePlan(f"{model_id} {quant} does not fit in {_gib(budget.ram)} of free RAM")
    working = _grow_context(model, best.assignment, budget, prefs, taken=False, top=prefs.agent_context)
    return _grow_context(model, working, budget, prefs, taken=False)


# --------------------------------------------------------------------------
# Memory budget


@dataclass
class _Budget:
    """Memory still free for models, and how fast each pool is."""

    gpu: int
    ram: int
    unified: bool
    backend: Backend | None
    gpu_speed: PoolSpeed | None
    cpu_speed: PoolSpeed
    split_seconds: float = 0.0  # what a model split between the pools adds per token (measured)
    # A split's prompt token: the GPU's time plus this per GB kept in RAM (measured; None: unknown).
    split_prompt_seconds_per_gb: float | None = None

    @property
    def has_gpu(self) -> bool:
        return self.backend is not None and self.gpu > 0

    def _ram_cost(self, gpu_part: int, cpu_part: int) -> int:
        # On unified memory, accelerator allocations come out of RAM too.
        return cpu_part + (gpu_part if self.unified else 0)

    def fits(self, gpu_part: int, cpu_part: int) -> bool:
        return gpu_part <= self.gpu and self._ram_cost(gpu_part, cpu_part) <= self.ram

    def take(self, a: Assignment) -> None:
        self.ram -= self._ram_cost(a.gpu_bytes, a.cpu_bytes)
        self.gpu -= a.gpu_bytes
        if self.unified:
            self.gpu = min(self.gpu, self.ram)

    def release(self, a: Assignment) -> None:
        self.ram += self._ram_cost(a.gpu_bytes, a.cpu_bytes)
        self.gpu += a.gpu_bytes
        if self.unified:
            self.gpu = min(self.gpu, self.ram)


def _speed_source_note(calibration: Calibration | None) -> Note:
    measured = []
    if calibration and calibration.cpu_bandwidth_gbs:
        measured.append("CPU")
    if calibration and calibration.gpu_bandwidth_gbs:
        measured.append("GPU")
    if measured:
        return Note(
            code="estimate.calibrated",
            message=f"{' and '.join(measured)} speeds use memory bandwidth measured on this machine (meitapo bench).",
        )
    return Note(
        code="estimate.unmeasured",
        message="Speeds are estimated from memory bandwidth, not measured yet. Run `meitapo bench` to measure.",
    )


SHARES = (100, 75, 50, 25)  # the parts of the machine the user may give to models (percent)


def threads_for(cores: int, share: int) -> int:
    """Threads for a model given `share` percent of `cores` (at least one)."""
    return max(1, round(cores * share / 100))


RESERVE_SHARE = 0.25  # of RAM kept for the system and the user's programs
RESERVE_MIN = 2 * GiB  # a desktop, a browser and an editor need at least this...
RESERVE_MAX = 8 * GiB  # ...and rarely more, even on a big machine


def ram_reserve(profile: HardwareProfile, calibration: Calibration | None = None) -> int:
    """RAM the plan leaves to everything else. Free memory is a snapshot: the browser
    and the editor grow after the model has loaded, and when RAM runs out the system
    kills the model (or worse, the user's programs). A quarter of RAM, at least 2 GiB
    (half of a tiny board's RAM), at most 8 GiB; more if a model already ran out of
    memory on this machine (`Calibration.ram_reserve_bytes`)."""
    total = profile.memory.total_bytes
    base = min(max(int(total * RESERVE_SHARE), min(RESERVE_MIN, total // 2)), RESERVE_MAX)
    learned = calibration.ram_reserve_bytes if calibration else None
    return max(base, learned or 0)


def raised_reserve(profile: HardwareProfile, calibration: Calibration | None = None) -> int:
    """The reserve after a model ran out of memory here: a tenth of RAM (at least 1 GiB)
    more each time, up to half of RAM (beyond that no model would fit anyway)."""
    total = profile.memory.total_bytes
    step = max(GiB, total // 10)
    return max(ram_reserve(profile, calibration), min(ram_reserve(profile, calibration) + step, total // 2))


def free_for_models(
    profile: HardwareProfile, prefs: Preferences | None = None, calibration: Calibration | None = None
) -> tuple[int, int]:
    """RAM and GPU memory a model may use now (after the reserve for other programs)."""
    budget = _budget(profile, prefs or Preferences(), [], calibration)
    return budget.ram, budget.gpu


def _budget(
    profile: HardwareProfile, prefs: Preferences, notes: list[Note], calibration: Calibration | None = None
) -> _Budget:
    reserve = prefs.ram_reserve_bytes
    if reserve is None:
        reserve = ram_reserve(profile, calibration)
        if calibration and calibration.ram_reserve_bytes and calibration.ram_reserve_bytes >= reserve:
            notes.append(
                Note(
                    code="memory.reserve_learned",
                    message=(
                        f"A model ran out of memory here before, so {_gib(reserve)} of RAM "
                        "is kept free for other programs."
                    ),
                )
            )
    # The user's part of the machine caps what is free: models never take more than it,
    # however much is free now.
    ram = max(0, min(profile.memory.available_bytes - reserve, profile.memory.total_bytes * prefs.share // 100))
    if prefs.share < 100:
        notes.append(
            Note(
                code="memory.share",
                message=f"Models may use {prefs.share}% of this computer: of its memory, GPU memory and CPU cores.",
            )
        )
    cpu = cpu_speed(profile, calibration)
    if prefs.share < 100 and cpu.prefill_rate:
        # The server gets that part of the cores (`threads_for`). Reading a prompt is compute:
        # it slows with the cores. Writing is memory reads: half of the cores still kept
        # most of the speed (Gemma 4 12B on an i5-12450H: 7.9 tok/s measured with 4 of 8
        # threads, where fewer cores scaled linearly estimated 2.5), so it is not scaled;
        # what a smaller part costs there is the layers that leave the GPU.
        part = threads_for(profile.cpu.physical_cores, prefs.share) / max(1, profile.cpu.physical_cores)
        cpu = replace(cpu, prefill_rate=cpu.prefill_rate * part)

    if profile.unified_memory:
        gpu = next((g for g in profile.gpus if g.usable and g.vram_bytes), None)
        if gpu is not None and gpu.vram_bytes is not None:
            notes.append(
                Note(
                    code="memory.unified",
                    message="CPU and GPU share memory: models run on the GPU straight from RAM.",
                )
            )
            return _Budget(
                gpu=min(gpu.vram_bytes, ram),
                ram=ram,
                unified=True,
                backend=gpu.backends[0],
                gpu_speed=gpu_speed([gpu], calibration),
                cpu_speed=cpu,
            )

    discrete = [g for g in profile.gpus if g.usable and not g.integrated and g.vram_bytes]
    backend = next((b for b in _BACKEND_PRIORITY if any(b in g.backends for g in discrete)), None)
    if backend is None:
        notes.append(Note(code="gpu.none_usable", message="No usable GPU: models run on the CPU."))
        return _Budget(gpu=0, ram=ram, unified=False, backend=None, gpu_speed=None, cpu_speed=cpu)

    group = [g for g in discrete if backend in g.backends]
    free = 0
    for g in group:
        known_free = g.vram_free_bytes if g.vram_free_bytes is not None else g.vram_bytes
        free += max(0, min((known_free or 0) - prefs.gpu_reserve_bytes, (g.vram_bytes or 0) * prefs.share // 100))
    # Each extra GPU in a layer split needs its own scratch buffers.
    free = max(0, free - BASE_COMPUTE_BYTES * (len(group) - 1))
    return _Budget(
        gpu=free,
        ram=ram,
        unified=False,
        backend=backend,
        gpu_speed=gpu_speed(group, calibration),
        cpu_speed=cpu,
        split_seconds=(calibration.split_token_seconds or 0.0) if calibration else 0.0,
        split_prompt_seconds_per_gb=calibration.split_prompt_seconds_per_gb if calibration else None,
    )


# --------------------------------------------------------------------------
# Fitting one configuration


def _speeds(
    budget: _Budget, active: float, kv_working: float, active_params_b: float, gpu_weights: float, gpu_kv: float,
    ram_weights: int = 0,
) -> tuple[float, float, float | None]:  # fmt: skip
    """(generation tok/s at the working context, generation tok/s with no
    context, prompt tok/s or None) with `gpu_weights` of the weights read per token
    and `gpu_kv` of the KV cache on the accelerator, the rest on the CPU. Each part is
    processed where it lives, one after the other, and a token that crosses between
    them pays the measured split cost. A split's prompt is read by the GPU whole: the
    engine copies the `ram_weights` bytes kept in RAM to it, batch by batch (Gemma 4 12B
    with 3 of 48 layers in RAM read 1,047 tok/s, where a CPU share would allow ~290)."""
    pools = [(gpu_weights, gpu_kv, budget.gpu_speed), (1 - gpu_weights, 1 - gpu_kv, budget.cpu_speed)]
    working = [(weights, kv, pool) for weights, kv, pool in pools if (weights > 0 or kv > 0) and pool is not None]
    decode = decode_empty = budget.split_seconds if len(working) == 2 else 0.0
    for weights, kv, pool in working:
        decode += pool.decode_seconds(weights * active, kv * kv_working)
        decode_empty += pool.decode_seconds(weights * active, 0.0)
    prefill: float | None
    if len(working) == 2:
        assert budget.gpu_speed is not None
        whole = budget.gpu_speed.prefill_seconds(active_params_b)
        copy = budget.split_prompt_seconds_per_gb
        prefill = whole + ram_weights / 1e9 * copy if whole is not None and copy is not None else None
    else:
        prefill = working[0][2].prefill_seconds(active_params_b) if working else None
    return 1 / decode, 1 / decode_empty, (1 / prefill if prefill else None)


def _fit(
    model: ModelSpec,
    quant: str,
    context: int,
    kv_type: str,
    budget: _Budget,
    working_context: int = WORKING_CONTEXT,
) -> Assignment | None:
    """Fastest placement of this configuration that fits the budget, if any."""
    weights = weight_bytes(model, quant)
    kv_cache = kv_cache_bytes(model, kv_type, context)
    kv_working = kv_read_bytes(model, min(working_context, context))
    overhead = compute_overhead_bytes(model, quant)
    active = active_bytes_per_token(model, quant)
    layers = model.layers

    def make(placement: Placement, gpu_layers: int, gpu_bytes: int, cpu_bytes: int, cpu_experts: int = 0) -> Assignment:
        """`cpu_experts`: layers whose experts are kept on the CPU."""
        gpu_weights = gpu_read_share(model, quant, gpu_layers, cpu_experts)
        decode, decode_empty, prefill = _speeds(
            budget, active, kv_working, model.active_b, gpu_weights, gpu_layers / layers,
            ram_weight_bytes(model, quant, gpu_layers, cpu_experts),
        )  # fmt: skip
        return Assignment(
            model_id=model.id,
            model_name=model.name,
            quant=quant,
            placement=placement,
            backend=budget.backend if gpu_layers else None,
            gpu_layers=gpu_layers,
            total_layers=layers,
            cpu_expert_layers=cpu_experts,
            context=context,
            kv_cache_type=kv_type,
            gpu_bytes=gpu_bytes,
            cpu_bytes=cpu_bytes,
            est_decode_tps=decode,
            est_decode_tps_empty=decode_empty,
            est_prefill_tps=prefill,
        )

    options = []
    if budget.has_gpu:
        # Where llama.cpp puts the bytes (estimate.gpu_weight_bytes): the input embedding
        # stays in RAM, the output matrix goes to the GPU with any layer.
        on_gpu = gpu_weight_bytes(model, quant, layers) + kv_cache + overhead
        in_ram = host_weight_bytes(model, quant, layers) + HOST_OVERHEAD_BYTES
        if budget.fits(on_gpu, in_ram):
            options.append(make(Placement.GPU, layers, on_gpu, in_ram))
        elif not budget.unified:
            output, layer_weights = layer_parts(model, quant)
            per_layer = (layer_weights + kv_cache) / layers
            n = min(layers - 1, int((budget.gpu - overhead - output) // per_layer))
            if n >= 1:
                kv_on_gpu = int(kv_cache * n / layers)
                gpu_part = gpu_weight_bytes(model, quant, n) + kv_on_gpu + overhead
                cpu_part = host_weight_bytes(model, quant, n) + kv_cache - kv_on_gpu + overhead
                if budget.fits(gpu_part, cpu_part):
                    options.append(make(Placement.SPLIT, n, gpu_part, cpu_part))
            experts = expert_bytes(model, quant)
            if experts is not None and model.expert_used_share is not None:
                # Every layer on the GPU but the experts of the first `kept` layers.
                per_layer_experts = experts / layers
                fixed = gpu_weight_bytes(model, quant, layers) - experts + kv_cache + overhead
                held = min(layers - 1, int((budget.gpu - fixed) // per_layer_experts)) if budget.gpu > fixed else -1
                if held >= 0:
                    kept = layers - held
                    gpu_part = gpu_weight_bytes(model, quant, layers, kept) + kv_cache + overhead
                    cpu_part = host_weight_bytes(model, quant, layers, kept) + overhead
                    if budget.fits(gpu_part, cpu_part):
                        options.append(make(Placement.SPLIT, layers, gpu_part, cpu_part, kept))
    on_cpu = weights + kv_cache + overhead
    if budget.fits(0, on_cpu):
        options.append(make(Placement.CPU, 0, 0, on_cpu))
    return max(options, key=lambda o: o.est_decode_tps, default=None)


# --------------------------------------------------------------------------
# Choosing among configurations


@dataclass
class _Candidate:
    model: ModelSpec
    assignment: Assignment
    score: float


def _limit(top: int | None, prefs: Preferences) -> int | None:
    """The longest context to try: `top` (None: the model's maximum), never past the
    user's limit (`prefs.max_context`)."""
    if prefs.max_context is None:
        return top
    return prefs.max_context if top is None else min(top, prefs.max_context)


def _context_ladder(model: ModelSpec, top: int | None, floor: int) -> list[int]:
    """Context sizes to try, largest first: top (None: the model's maximum), top/2, ...
    down to floor."""
    context = model.context_max if top is None else min(top, model.context_max)
    sizes = []
    while context >= floor:
        sizes.append(context)
        context //= 2
    return sizes


def _score(model: ModelSpec, a: Assignment, preferred_context: int, speed_target: float) -> float:
    # Gentle penalties: below the preferred context the agent forgets more
    # often; below a comfortable speed every agent step takes longer.
    context_factor = min(1.0, a.context / preferred_context) ** 0.1
    comfort = speed_target * SPEED_COMFORT_MULTIPLIER
    speed_factor = min(1.0, a.est_decode_tps / comfort) ** 0.1
    quant_factor = model_quant_quality(model, a.quant)
    return model.score * quant_factor * KV_QUALITY[a.kv_cache_type] * context_factor * speed_factor


def _candidates(
    models: list[ModelSpec],
    budget: _Budget,
    *,
    top_context: int | None,
    min_context: int,
    preferred_context: int,
    speed_target: float,
    working_context: int = WORKING_CONTEXT,
) -> list[_Candidate]:
    found = []
    for model in models:
        for quant in model.quants:
            for context in _context_ladder(model, top_context, min_context):
                fits = [_fit(model, quant, context, kv, budget, working_context) for kv in KV_TYPES]
                fitted = [a for a in fits if a is not None]
                # A better cache type (f16 over q8_0: 1% by the score) never wins by moving
                # layers off the GPU: the score's gentle speed factor let f16 at 22 tok/s
                # beat q8_0 whole at 30. Only the fastest placement's types are offered.
                fastest = max((a.est_decode_tps for a in fitted), default=0.0)
                for assignment in fitted:
                    if assignment.est_decode_tps >= fastest:
                        score = _score(model, assignment, preferred_context, speed_target)
                        found.append(_Candidate(model, assignment, score))
    return found


def _best(candidates: list[_Candidate], min_tps: float) -> _Candidate | None:
    fast_enough = [c for c in candidates if c.assignment.est_decode_tps >= min_tps]
    return max(
        fast_enough,
        key=lambda c: (c.score, c.assignment.context, c.assignment.est_decode_tps),
        default=None,
    )


def _choose_main(
    catalog: Catalog,
    budget: _Budget,
    prefs: Preferences,
    speed: SpeedPreference,
    installed: frozenset[tuple[str, str]] = frozenset(),
) -> tuple[_Candidate | None, bool]:
    """Best main model for a speed preference, and whether it reached the target."""
    target = SPEED_TARGET_TPS[speed]
    options = _candidates(
        catalog.for_role("main"),
        budget,
        top_context=_limit(prefs.preferred_context, prefs),
        min_context=prefs.min_context,
        preferred_context=prefs.preferred_context,
        speed_target=target,
    )
    best = _best(options, target)
    if best is not None:
        return _keep_installed(best, options, target, installed), True
    # Nothing reaches the target: take the fastest option (the strongest among
    # near-equally fast ones), so a faster preference never ends up slower.
    usable = [c for c in options if c.assignment.est_decode_tps >= SPEED_FLOOR_TPS]
    if not usable:
        return None, False
    fastest = max(c.assignment.est_decode_tps for c in usable)
    return _best(usable, fastest * 0.97), False


def _keep_installed(
    best: _Candidate, options: list[_Candidate], target: float, installed: frozenset[tuple[str, str]]
) -> _Candidate:
    """An installed model that reaches the target over a download that is not
    DOWNLOAD_GAIN times as strong. Seen: Gemma 4 12B from Ollama (Q4_0) was installed, and
    the setup recommended downloading Gemma 4 12B Q4_K_M, 7 GB for the same model. An
    installed model of an old generation is not among `options` (`Catalog.for_role`): the
    score, by size, does not see what the new generation gains."""
    if not installed or (best.model.id, best.assignment.quant) in installed:
        return best
    have = _best([c for c in options if (c.model.id, c.assignment.quant) in installed], target)
    return have if have is not None and best.score < have.score * DOWNLOAD_GAIN else best


def _alternatives(
    catalog: Catalog, budget: _Budget, prefs: Preferences, chosen: _Candidate
) -> dict[SpeedPreference, Assignment]:
    """What the main model would be under the other speed preferences."""
    found = {}
    for preference in SpeedPreference:
        if preference is prefs.speed:
            continue
        other, _ = _choose_main(catalog, budget, prefs, preference)
        if other is not None and (other.model.id, other.assignment.quant) != (
            chosen.model.id,
            chosen.assignment.quant,
        ):
            found[preference] = other.assignment
    return found


def _grow_context(
    model: ModelSpec,
    current: Assignment,
    budget: _Budget,
    prefs: Preferences,
    *,
    taken: bool,
    top: int | None = None,
) -> Assignment:
    """A longer context for the main model, the longest that is worth it:
    - up to `agent_context`, what agent work needs, at up to AGENT_CONTEXT_COST of speed,
      within the memory set aside for models (`budget`: its RAM part is the fixed share,
      never the rest; decision 11);
    - past it, up to the model's own maximum, as long as it costs no speed: memory left
      in the budget after the guard and reviewer, with no layer leaving the GPU, and
      generation with the whole context in use keeps FULL_CONTEXT_SPEED of the speed.
      The chat's history fills the context before it is shortened, so a context that
      slows every token when full is not free even when memory is (decision 64).
    Either may take a smaller cache type (q8_0 for f16) to fit.
    `taken`: `budget` already holds `current` (the plan's), else it is all free.
    `top`: the longest to try (None: the model's maximum), never past `prefs.max_context`."""
    trial = replace(budget)
    if taken:
        trial.release(current)
    # A smaller cache type halves the cache for 1% by the score (KV_QUALITY): Qwen3.5 9B
    # on an 8 GB card holds 64K with q8_0 where f16 stopped at 32K.
    kv_types = sorted(KV_TYPES, key=lambda t: (t != current.kv_cache_type, -KV_QUALITY[t]))
    for context in _context_ladder(model, _limit(top, prefs), current.context + 1):
        for kv_type in kv_types:
            bigger = _fit(model, current.quant, context, kv_type, trial)
            if bigger is None:
                continue
            needed = context <= prefs.agent_context and (
                bigger.est_decode_tps >= current.est_decode_tps * AGENT_CONTEXT_COST
            )
            if needed or (_same_place(bigger, current) and _usable_when_full(model, bigger, trial, prefs)):
                if taken:
                    budget.release(current)
                    budget.take(bigger)
                return bigger
    return current


def _same_place(bigger: Assignment, current: Assignment) -> bool:
    """Whether a longer context keeps every layer (and expert) where it was."""
    return (bigger.placement, bigger.gpu_layers, bigger.cpu_expert_layers) == (
        current.placement, current.gpu_layers, current.cpu_expert_layers
    )  # fmt: skip


def _usable_when_full(model: ModelSpec, a: Assignment, budget: _Budget, prefs: Preferences) -> bool:
    """Whether generating with all of `a`'s context in use keeps FULL_CONTEXT_SPEED of
    its speed at the working context, or a comfortable speed anyway (a fast model loses
    much of its speed and is still quick): each token reads the cache of every token
    before it, slowly where attention is slow (a CPU) and for models that cache every layer."""
    full = _fit(model, a.quant, a.context, a.kv_cache_type, budget, working_context=a.context)
    comfort = SPEED_TARGET_TPS[prefs.speed] * SPEED_COMFORT_MULTIPLIER
    return full is not None and full.est_decode_tps >= min(a.est_decode_tps * FULL_CONTEXT_SPEED, comfort)


def _plan_guard(
    catalog: Catalog, budget: _Budget, main: _Candidate, notes: list[Note]
) -> tuple[GuardMode, Assignment | None]:
    # A second copy of the main model would only duplicate it: share it instead.
    others = [m for m in catalog.for_role("guard") if m.id != main.model.id]
    options = _candidates(
        others,
        budget,
        top_context=GUARD_CONTEXT,
        min_context=GUARD_CONTEXT,
        preferred_context=GUARD_CONTEXT,
        speed_target=GUARD_MIN_TPS,
        working_context=GUARD_WORKING_CONTEXT,
    )
    guard = _best(options, GUARD_MIN_TPS)
    if guard is not None:
        budget.take(guard.assignment)
        notes.append(
            Note(
                code="guard.dedicated",
                message=f"Guard: {guard.model.name} runs alongside and checks risky actions before they execute.",
            )
        )
        return GuardMode.DEDICATED, guard.assignment
    if "guard" in main.model.roles or main.assignment.est_decode_tps >= SHARED_GUARD_MIN_TPS:
        notes.append(
            Note(
                code="guard.shared",
                message="Guard: the main model also checks risky actions (no room or need for a separate one).",
            )
        )
        return GuardMode.SHARED, None
    notes.append(
        Note(
            code="guard.rules",
            message="Guard: rules only (no room or speed for a model check); unclear actions are sent to you.",
        )
    )
    return GuardMode.RULES, None


def _plan_reviewer(
    catalog: Catalog, budget: _Budget, prefs: Preferences, main: _Candidate, notes: list[Note]
) -> tuple[ReviewerMode, Assignment | None]:
    threshold = REVIEWER_MIN_RELATIVE_SCORE * main.model.score
    others = [
        m for m in catalog.for_role("reviewer") if m.family != main.model.family and m.score >= threshold
    ]
    target = SPEED_TARGET_TPS[prefs.speed]
    options = _candidates(
        others,
        budget,
        top_context=prefs.preferred_context,
        min_context=REVIEWER_MIN_CONTEXT,
        preferred_context=prefs.preferred_context,
        speed_target=target,
    )
    reviewer = _best(options, target)
    if reviewer is not None:
        budget.take(reviewer.assignment)
        notes.append(
            Note(
                code="reviewer.cross_model",
                message=(
                    f"Reviewer: {reviewer.model.name}, a different model family, "
                    "so it tends to catch different mistakes."
                ),
            )
        )
        return ReviewerMode.CROSS_MODEL, reviewer.assignment
    notes.append(
        Note(
            code="reviewer.same_model",
            message="Reviewer: the main model with a fresh context, so it judges the result without the author's reasoning.",
        )
    )
    return ReviewerMode.SAME_MODEL, None


def _check_disk(
    profile: HardwareProfile, catalog: Catalog, assignments: list[Assignment | None], notes: list[Note]
) -> None:
    if profile.disk_free_bytes is None:
        return
    needed = sum(weight_bytes(catalog.get(a.model_id), a.quant) for a in assignments if a is not None)
    if needed > profile.disk_free_bytes:
        notes.append(
            Note(
                code="disk.insufficient",
                message=(
                    f"The chosen models need {_gib(needed)} of disk, but only "
                    f"{_gib(profile.disk_free_bytes)} is free where models are stored."
                ),
            )
        )


def _gib(n: int) -> str:
    return f"{n / GiB:.1f} GiB"


def choose_reviewer(
    profile: HardwareProfile,
    catalog: Catalog,
    main: Assignment,
    installed: set[tuple[str, str]],
    prefs: Preferences | None = None,
    calibration: Calibration | None = None,
) -> ReviewerChoice | None:
    """The strongest installed model, at least REVIEWER_MIN_GAIN times as strong as the
    running main model, that reviews at REVIEWER_MIN_TPS or faster: beside the main model
    when it fits in what that leaves, else alone. Equal strength: beside first (no swap),
    then another family (it tends to catch other mistakes). None: the main model reviews
    its own work with a fresh context."""
    prefs = prefs or Preferences()
    author = catalog.get(main.model_id)
    floor = author.score * model_quant_quality(author, main.quant) * REVIEWER_MIN_GAIN
    found: list[tuple[float, bool, bool, Assignment]] = []
    for model_id, quant in sorted(installed):
        try:
            spec = catalog.get(model_id)
        except KeyError:
            continue
        if model_id == main.model_id or "reviewer" not in spec.roles or quant not in spec.quants:
            continue
        strength = spec.score * model_quant_quality(spec, quant)
        if strength < floor:
            continue
        one = [spec.model_copy(update={"quants": (quant,)})]
        beside = _budget(profile, prefs, [], calibration)
        beside.take(main)
        for alongside, budget in ((True, beside), (False, _budget(profile, prefs, [], calibration))):
            best = _best(
                _candidates(
                    one, budget, top_context=prefs.preferred_context, min_context=REVIEWER_MIN_CONTEXT,
                    preferred_context=prefs.preferred_context, speed_target=REVIEWER_MIN_TPS,
                ),
                REVIEWER_MIN_TPS,
            )  # fmt: skip
            if best is not None:
                found.append((strength, alongside, spec.family != author.family, best.assignment))
                break
    if not found:
        return None
    _, alongside, _, assignment = max(found, key=lambda f: f[:3])
    return ReviewerChoice(assignment=assignment, alongside=alongside)
