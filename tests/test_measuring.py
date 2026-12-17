"""What the first run of a model measures (planner/measuring.py)."""

from __future__ import annotations

from conftest import load_profile

from meitapo.calibration import Calibration
from meitapo.catalog import Catalog
from meitapo.catalog.estimate import active_bytes_per_token
from meitapo.engines.bench import Speeds, bench_result
from meitapo.planner import Placement, Preferences, assign
from meitapo.planner.measuring import cpu_alternative, should_measure, was_measured, worth_checking_cpu

CATALOG = Catalog.load_default()
SPEEDS = Speeds(short_context=40, short_decode_tps=20, long_context=1040, long_decode_tps=18,
                prompt_tokens=1024, prefill_tps=200)  # fmt: skip


def _measured(calibration: Calibration, a) -> Calibration:
    return calibration.with_result(bench_result(CATALOG.get(a.model_id), a, SPEEDS, threads=4))


def _active(a) -> int:
    return active_bytes_per_token(CATALOG.get(a.model_id), a.quant)


def _wants(calibration: Calibration | None, a) -> bool:
    return should_measure(calibration, a, _active(a))


def test_a_pool_is_measured_once_per_size_class_twice_at_most():
    # A token's fixed cost (kernel launches, thread syncs) and the pool's bandwidth can only
    # be told apart with models of two sizes: a second size class is measured once.
    cpu_only = load_profile("laptop_cpu_only_8gb")
    a = assign(cpu_only, CATALOG, "qwen3-1.7b", "Q4_K_M")
    assert a.placement is Placement.CPU
    assert _wants(None, a)
    calibration = _measured(Calibration(fingerprint="x"), a)
    assert not _wants(calibration, a)
    similar = assign(cpu_only, CATALOG, "qwen3.5-2b", "Q4_K_M")  # within SIZE_SPREAD of 1.7B
    assert not _wants(calibration, similar)
    smaller = assign(cpu_only, CATALOG, "qwen3-0.6b", "Q4_K_M")  # 2.8x smaller
    assert _wants(calibration, smaller)
    calibration = _measured(calibration, smaller)
    bigger = a.model_copy(update={"model_id": "qwen3-8b"})  # a third size (5 GB): two are enough
    assert not _wants(calibration, bigger)


def test_a_split_model_is_measured_once_per_configuration():
    split = assign(load_profile("laptop_i7_mx150_nvidia"), CATALOG, "qwen3-8b", "Q4_K_M")
    assert split.placement is Placement.SPLIT
    calibration = _measured(Calibration(fingerprint="x"), split)
    assert was_measured(calibration, split)
    assert not _wants(calibration, split)  # it calibrates no pool, but it was measured


def test_splitting_is_costed_once_both_pools_were_measured_alone():
    laptop = load_profile("laptop_i7_mx150_nvidia")  # a 2 GB GPU
    gpu = assign(load_profile("workstation_rtx4090_64gb"), CATALOG, "qwen3-0.6b", "Q4_K_M")
    cpu = cpu_alternative(laptop, CATALOG, "qwen3-0.6b", "Q4_K_M", Preferences(), None)
    split = assign(laptop, CATALOG, "qwen3-8b", "Q4_K_M")
    assert (gpu.placement, cpu.placement, split.placement) == (Placement.GPU, Placement.CPU, Placement.SPLIT)
    pools = _measured(_measured(Calibration(fingerprint="x"), gpu), cpu)
    assert _wants(pools, split)
    costed = _measured(pools, split)
    assert costed.split_token_seconds is not None and not _wants(costed, split)
    # Measured before results kept their GPU share: it cannot be costed, so once more.
    old = pools.model_copy(update={"results": (*pools.results, costed.results[-1].model_copy(update={"gpu_share": None}))})
    assert _wants(old, split)


def test_a_layer_split_measured_is_not_the_experts_split():
    layers = assign(load_profile("laptop_i7_mx150_nvidia"), CATALOG, "qwen3-8b", "Q4_K_M")
    calibration = _measured(Calibration(fingerprint="x"), layers)
    experts = layers.model_copy(update={"gpu_layers": layers.total_layers, "cpu_expert_layers": 5})
    assert was_measured(calibration, layers) and not was_measured(calibration, experts)


def test_the_cpu_is_checked_only_when_it_could_be_close():
    workstation = load_profile("workstation_rtx4090_64gb")
    prefs = Preferences()
    planned = assign(workstation, CATALOG, "qwen3-1.7b", "Q4_K_M", prefs)
    cpu = cpu_alternative(workstation, CATALOG, "qwen3-1.7b", "Q4_K_M", prefs, None)
    assert planned.placement is Placement.GPU and cpu.placement is Placement.CPU
    assert not worth_checking_cpu(planned, cpu, None)  # an RTX 4090 is far ahead of RAM
    slow_gpu = planned.model_copy(update={"est_decode_tps": cpu.est_decode_tps * 1.5})
    assert worth_checking_cpu(slow_gpu, cpu, None)
    moved = cpu  # the plan moved to the CPU on its estimate: confirm it by measuring
    assert worth_checking_cpu(moved, cpu, None)
    assert not worth_checking_cpu(slow_gpu, cpu, _measured(Calibration(fingerprint="x"), cpu))  # already known


def test_unified_memory_has_no_cpu_alternative():
    mac = load_profile("macbook_m3_max_64gb")
    assert cpu_alternative(mac, CATALOG, "qwen3-1.7b", "Q4_K_M", Preferences(), None) is None
