"""What to measure the first time a model runs on a machine (pure).

The planner places a model on the GPU or the CPU (or splits it) from estimated speeds.
An estimate can be far off: a small or old GPU, a build whose backend is slow on this
card, memory slower than the spec tables say. So the first launch measures the
configuration the planner chose, while it is loaded anyway; when the CPU could still
be close to it, the CPU is measured too; then the plan is made again with measured
speeds (calibration.py), and the faster placement runs.

Measuring is bounded, and each run teaches the calibration something new: a pool never
measured; a pool measured only with models of about one size, when a model SIZE_SPREAD
times bigger or smaller runs there (that separates its fixed cost per token from its
bandwidth); the first split between GPU and CPU once both were measured alone (its own
cost per token). Never the same configuration twice.
"""

from __future__ import annotations

from meitapo.calibration import SIZE_SPREAD, BenchResult, Calibration
from meitapo.catalog import Catalog
from meitapo.hardware.types import HardwareProfile
from meitapo.planner.planner import Assignment, NoFeasiblePlan, Placement, Preferences, assign

# The CPU is measured when its estimate reaches this share of the GPU's speed: below
# it, even an estimate off by half would not make the CPU faster.
CPU_CHECK_SHARE = 0.5


def pools(a: Assignment) -> tuple[str, ...]:
    """The memory pools an assignment runs on."""
    return {Placement.GPU: ("gpu",), Placement.CPU: ("cpu",), Placement.SPLIT: ("gpu", "cpu")}[a.placement]


def _results(calibration: Calibration | None, a: Assignment) -> list[BenchResult]:
    """Measurements of this configuration (model, quant, placement, layers on the GPU)."""
    return [
        r for r in (calibration.counted() if calibration else ())
        if r.model_id == a.model_id and r.quant == a.quant and r.placement == a.placement.value
        and r.gpu_layers == a.gpu_layers and r.cpu_expert_layers == a.cpu_expert_layers
    ]  # fmt: skip


def was_measured(calibration: Calibration | None, a: Assignment) -> bool:
    """Whether this configuration was measured here."""
    return bool(_results(calibration, a))


def pool_measured(calibration: Calibration | None, pool: str) -> bool:
    return calibration is not None and getattr(calibration, f"{pool}_source_bytes") > 0


def should_measure(calibration: Calibration | None, a: Assignment, active_bytes: int) -> bool:
    """Measure a launch when it teaches the calibration something (see the module's
    docstring). `active_bytes`: what the model reads per token."""
    if any(not pool_measured(calibration, pool) for pool in pools(a)):
        return not was_measured(calibration, a)  # a split alone calibrates no pool
    assert calibration is not None
    if a.placement is Placement.SPLIT:
        # A split recorded before its GPU share was kept cannot be costed: measured again.
        known = any(r.gpu_share is not None for r in _results(calibration, a))
        return calibration.split_token_seconds is None and not known
    # A second size class only: if the line through two is not physical (noise), a third
    # measurement would not be trusted more.
    sizes = [r.active_bytes_per_token for r in calibration.counted() if r.placement == pools(a)[0]]
    one_class = max(sizes) < SIZE_SPREAD * min(sizes)
    new_size = all(max(s, active_bytes) >= SIZE_SPREAD * min(s, active_bytes) for s in sizes)
    return one_class and new_size and not was_measured(calibration, a)


def cpu_alternative(
    profile: HardwareProfile,
    catalog: Catalog,
    model_id: str,
    quant: str,
    prefs: Preferences,
    calibration: Calibration | None,
) -> Assignment | None:
    """The same model on the CPU alone, if it fits; None on unified memory (the GPU
    reads the same memory faster, there is nothing to compare)."""
    if profile.unified_memory:
        return None
    try:
        return assign(profile.model_copy(update={"gpus": ()}), catalog, model_id, quant, prefs, calibration)
    except NoFeasiblePlan:
        return None


def worth_checking_cpu(planned: Assignment, cpu: Assignment | None, calibration: Calibration | None) -> bool:
    """Whether to measure the CPU too, once the GPU was measured: the CPU never was
    here, and either the plan now moved to it (on its estimate alone) or its estimate is
    close enough that it might be faster."""
    if cpu is None or pool_measured(calibration, "cpu"):
        return False
    return planned.gpu_layers == 0 or cpu.est_decode_tps >= CPU_CHECK_SHARE * planned.est_decode_tps
