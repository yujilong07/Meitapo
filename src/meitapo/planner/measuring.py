"""What to measure the first time a model runs on a machine (pure).

The planner places a model on the GPU or the CPU (or splits it) from estimated speeds.
An estimate can be far off: a small or old GPU, a build whose backend is slow on this
card, memory slower than the spec tables say. So the first launch measures the
configuration the planner chose, while it is loaded anyway; when the CPU could still
be close to it, the CPU is measured too; then the plan is made again with measured
speeds (calibration.py), and the faster placement runs.

Measuring is bounded: once per memory pool on a machine, and once per configuration.
"""

from __future__ import annotations

from meitapo.calibration import Calibration
from meitapo.catalog import Catalog
from meitapo.hardware.types import HardwareProfile
from meitapo.planner.planner import Assignment, NoFeasiblePlan, Placement, Preferences, assign

# The CPU is measured when its estimate reaches this share of the GPU's speed: below
# it, even an estimate off by half would not make the CPU faster.
CPU_CHECK_SHARE = 0.5


def pools(a: Assignment) -> tuple[str, ...]:
    """The memory pools an assignment runs on."""
    return {Placement.GPU: ("gpu",), Placement.CPU: ("cpu",), Placement.SPLIT: ("gpu", "cpu")}[a.placement]


def was_measured(calibration: Calibration | None, a: Assignment) -> bool:
    """Whether this configuration (model, quant, placement, layers on the GPU) was measured here."""
    return calibration is not None and any(
        r.model_id == a.model_id and r.quant == a.quant and r.placement == a.placement.value
        and r.gpu_layers == a.gpu_layers and r.cpu_expert_layers == a.cpu_expert_layers
        for r in calibration.results
    )  # fmt: skip


def pool_measured(calibration: Calibration | None, pool: str) -> bool:
    return calibration is not None and getattr(calibration, f"{pool}_source_bytes") > 0


def should_measure(calibration: Calibration | None, a: Assignment) -> bool:
    """Measure a launch when a pool it runs on was never measured here, unless this
    very configuration already was (a split model calibrates no pool on its own)."""
    if was_measured(calibration, a):
        return False
    return any(not pool_measured(calibration, pool) for pool in pools(a))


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
