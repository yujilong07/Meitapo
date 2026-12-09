"""What the first run of a model measures (planner/measuring.py)."""

from __future__ import annotations

from conftest import load_profile

from meitapo.calibration import Calibration
from meitapo.catalog import Catalog
from meitapo.engines.bench import Speeds, bench_result
from meitapo.planner import Placement, Preferences, assign
from meitapo.planner.measuring import cpu_alternative, should_measure, was_measured, worth_checking_cpu

CATALOG = Catalog.load_default()
SPEEDS = Speeds(short_context=40, short_decode_tps=20, long_context=1040, long_decode_tps=18,
                prompt_tokens=1024, prefill_tps=200)  # fmt: skip


def _measured(calibration: Calibration, a) -> Calibration:
    return calibration.with_result(bench_result(CATALOG.get(a.model_id), a, SPEEDS, threads=4))


def test_a_pool_is_measured_once():
    cpu_only = load_profile("laptop_cpu_only_8gb")
    a = assign(cpu_only, CATALOG, "qwen3-1.7b", "Q4_K_M")
    assert a.placement is Placement.CPU
    assert should_measure(None, a)
    calibration = _measured(Calibration(fingerprint="x"), a)
    assert not should_measure(calibration, a)
    other = assign(cpu_only, CATALOG, "qwen3-0.6b", "Q4_K_M")  # another model, the same pool
    assert not should_measure(calibration, other)


def test_a_split_model_is_measured_once_per_configuration():
    split = assign(load_profile("laptop_i7_mx150_nvidia"), CATALOG, "qwen3-8b", "Q4_K_M")
    assert split.placement is Placement.SPLIT
    calibration = _measured(Calibration(fingerprint="x"), split)
    assert was_measured(calibration, split)
    assert not should_measure(calibration, split)  # it calibrates no pool, but it was measured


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
