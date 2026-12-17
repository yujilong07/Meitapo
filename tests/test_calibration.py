from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import load_profile

from meitapo.calibration import BenchResult, Calibration, CalibrationStore, fingerprint
from meitapo.catalog import Catalog
from meitapo.catalog.estimate import active_bytes_per_token, kv_read_bytes, ram_weight_bytes
from meitapo.engines.bench import filler_prompt, measure
from meitapo.hardware.types import GiB
from meitapo.catalog.spec import ModelSpec
from meitapo.planner import Placement, Preferences, assign, plan
from meitapo.planner.speed import WORKING_CONTEXT, PoolSpeed, cpu_speed

# A machine whose truth we know: weights at 10 GB/s, KV cache at 2 GB/s.
WEIGHT_GBS, ATTENTION_GBS = 10.0, 2.0
ACTIVE, KV_PER_TOKEN = 2e9, 1e5


def _tps(context: float) -> float:
    return 1 / (ACTIVE / (WEIGHT_GBS * 1e9) + KV_PER_TOKEN * context / (ATTENTION_GBS * 1e9))


def _result(placement: str = "cpu", active: float = ACTIVE, **overrides) -> BenchResult:
    values = dict(
        model_id="m", quant="Q4_K_M", placement=placement, gpu_layers=0, threads=4,
        active_bytes_per_token=int(active), active_params_b=4.0, kv_cache_type="f16", kv_bytes_per_token=KV_PER_TOKEN,
        short_context=50, short_decode_tps=_tps(50), long_context=1500, long_decode_tps=_tps(1500),
        prompt_tokens=1400, prefill_tps=15.0, layers_as_planned=True,
    )  # fmt: skip
    return BenchResult(**(values | overrides))


def test_two_points_separate_weight_and_attention_bandwidth():
    r = _result()
    assert r.weight_bandwidth_gbs == pytest.approx(WEIGHT_GBS)
    assert r.attention_bandwidth_gbs == pytest.approx(ATTENTION_GBS)
    assert r.prefill_rate == pytest.approx(15.0 * 4.0)


def test_noisy_runs_where_long_context_looks_faster_still_give_weight_bandwidth():
    r = _result(long_decode_tps=_tps(50) * 1.05)
    assert r.attention_bandwidth_gbs is None
    assert r.weight_bandwidth_gbs == pytest.approx(ACTIVE * _tps(50) / 1e9)


def test_bigger_models_calibrate_and_splits_do_not():
    cal = Calibration(fingerprint="x")
    big = _result(active=4e9, short_decode_tps=2.0, long_decode_tps=1.8)
    small = _result(active=0.4e9, short_decode_tps=40.0, long_decode_tps=20.0)
    cal = cal.with_result(big).with_result(small)
    assert cal.cpu_source_bytes == int(4e9)
    assert cal.cpu_bandwidth_gbs == pytest.approx(big.weight_bandwidth_gbs)
    assert cal.calibrates(big) and not cal.calibrates(small)
    assert len(cal.results) == 2

    split = _result(placement="split")
    after = cal.with_result(split)
    assert after.cpu_bandwidth_gbs == cal.cpu_bandwidth_gbs and after.gpu_bandwidth_gbs is None
    assert not after.calibrates(split)

    gpu = cal.with_result(_result(placement="gpu", active=1e9))
    assert gpu.gpu_bandwidth_gbs is not None and gpu.cpu_bandwidth_gbs == cal.cpu_bandwidth_gbs


def _timed(placement: str, active: float, tps: float, gpu_share: float | None = None) -> BenchResult:
    """A result whose tokens take 1/tps seconds with no context in use."""
    return _result(
        placement=placement, active=active, short_context=0, short_decode_tps=tps, long_decode_tps=tps,
        gpu_share=gpu_share,
    )  # fmt: skip


# The owner's laptop (RTX 4060 8 GB, i5-12450H, llama.cpp b13024 CUDA), measured: Qwen3
# 1.7B and Qwen3.5 9B whole on the GPU, Qwen3 1.7B on the CPU, Gemma 4 12B with 45 of 48
# layers on the GPU.
LAPTOP = (
    _timed("gpu", 1.107e9, 154.1),
    _timed("gpu", 5.68e9, 37.6),
    _timed("cpu", 1.107e9, 32.2),
    _timed("split", 6.976e9, 23.5, gpu_share=45 / 48),
)


def _calibrated(*results: BenchResult) -> Calibration:
    calibration = Calibration(fingerprint="x")
    for r in results:
        calibration = calibration.with_result(r)
    return calibration


def test_models_of_two_sizes_separate_a_fixed_cost_per_token_from_bandwidth():
    # t0 alone made Qwen3 1.7B read at 171 GB/s and Qwen3.5 9B at 214 on one GPU: ~1.6 ms
    # of every token is not reading weights.
    one_size = _calibrated(LAPTOP[0])
    assert one_size.gpu_token_seconds is None
    assert one_size.gpu_bandwidth_gbs == pytest.approx(1.107 * 154.1, rel=0.01)
    both = _calibrated(*LAPTOP[:2])
    assert both.gpu_token_seconds == pytest.approx(0.0016, rel=0.05)
    assert both.gpu_bandwidth_gbs == pytest.approx(227, rel=0.02)
    assert both.calibrates(LAPTOP[0]) and both.calibrates(LAPTOP[1])
    # A line that is not physical (noise: the bigger model measured faster) is not
    # trusted: the biggest model's figure stays.
    noisy = _calibrated(_timed("gpu", 1e9, 10.0), _timed("gpu", 4e9, 11.0))
    assert noisy.gpu_token_seconds is None and noisy.gpu_bandwidth_gbs == pytest.approx(44.0)


def test_a_measured_split_costs_what_its_two_parts_do_not_explain():
    # On the owner's laptop a split costs nothing beyond its two parts.
    assert _calibrated(*LAPTOP).split_token_seconds == pytest.approx(0.0, abs=0.0005)
    # A machine where each token crossing between GPU and CPU costs 5 ms more.
    pools = _calibrated(*LAPTOP[:3])
    parts = (pools.gpu_token_seconds or 0) + 7e9 * (0.9 / (pools.gpu_bandwidth_gbs * 1e9) + 0.1 / (pools.cpu_bandwidth_gbs * 1e9))
    slow = _timed("split", 7e9, 1 / (parts + 0.005), gpu_share=0.9)
    costed = _calibrated(*LAPTOP[:3], slow)
    assert costed.split_token_seconds == pytest.approx(0.005, rel=0.01) and costed.calibrates(slow)
    old = slow.model_copy(update={"gpu_share": None})  # recorded before shares were kept
    assert _calibrated(*LAPTOP[:3], old).split_token_seconds is None
    assert _calibrated(LAPTOP[0], slow).split_token_seconds is None  # the CPU never measured alone


def test_fingerprint_ignores_free_memory_but_not_hardware():
    profile = load_profile("laptop_i7_mx150_nouveau")
    busier = profile.model_copy(update={"memory": profile.memory.model_copy(update={"available_bytes": GiB})})
    assert fingerprint(profile) == fingerprint(busier)
    assert fingerprint(profile) != fingerprint(load_profile("laptop_i7_mx150_nvidia"))


def test_store_keeps_one_calibration_per_machine(tmp_path: Path):
    store = CalibrationStore(tmp_path / "calibration.json")
    laptop, other = load_profile("laptop_i7_mx150_nouveau"), load_profile("desktop_rtx3060_32gb")
    assert store.load(laptop) is None
    store.add(laptop, _result())
    assert CalibrationStore(store.path).load(laptop).cpu_bandwidth_gbs == pytest.approx(WEIGHT_GBS)
    assert store.load(other) is None


def test_tuned_engine_settings_are_kept_per_kind_of_run(tmp_path: Path):
    from meitapo.calibration import EngineFlags

    store = CalibrationStore(tmp_path / "calibration.json")
    laptop = load_profile("laptop_i7_mx150_nouveau")
    store.add(laptop, _result())
    store.set_flags(laptop, "cpu", "f16", EngineFlags(flash_attn="off", threads_batch=8))
    calibration = CalibrationStore(store.path).load(laptop)
    assert calibration.flags_for("cpu", "f16") == EngineFlags(flash_attn="off", threads_batch=8)
    assert calibration.flags_for("cpu", "q8_0") is None and calibration.flags_for("gpu", "f16") is None
    assert calibration.cpu_bandwidth_gbs == pytest.approx(WEIGHT_GBS)  # the measurements stay


def test_store_survives_an_old_or_broken_file(tmp_path: Path):
    path = tmp_path / "calibration.json"
    path.write_text(json.dumps({"machines": {"abc": {"fingerprint": "abc", "bogus": 1}}}))
    store = CalibrationStore(path)
    assert store.load(load_profile("laptop_i7_mx150_nouveau")) is None
    store.add(load_profile("laptop_i7_mx150_nouveau"), _result())  # overwrites cleanly


# --- the planner with measurements ------------------------------------------------------


def test_measured_speeds_drive_the_plan(catalog: Catalog):
    profile = load_profile("laptop_i7_mx150_nouveau")
    cal = Calibration(fingerprint=fingerprint(profile)).with_result(_result())
    result = plan(profile, catalog, calibration=cal)
    main = result.main
    model = catalog.get(main.model_id)
    kv_working = kv_read_bytes(model, min(WORKING_CONTEXT, main.context))
    expected = 1 / PoolSpeed(WEIGHT_GBS, ATTENTION_GBS, 60.0).decode_seconds(
        active_bytes_per_token(model, main.quant), kv_working
    )
    assert main.est_decode_tps == pytest.approx(expected)
    assert main.est_prefill_tps == pytest.approx(60.0 / model.active_b)
    assert "estimate.calibrated" in {n.code for n in result.notes}


GEMMA = ModelSpec(
    id="g", name="G", family="gemma", params_b=11.9, layers=48, kv_heads=1, head_dim=512, context_max=262144,
    quants=("Q4_0",), file_size_gb={"Q4_0": 6.98}, swa_layers=40, swa_window=1024, swa_kv_heads=8,
    swa_head_dim=256, roles=("main",),
)  # fmt: skip


def _free_laptop():
    laptop = load_profile("laptop_rtx4060_intel_16gb")  # recorded with a model loaded: its GPU is free here
    return laptop.model_copy(update={"gpus": tuple(
        g.model_copy(update={"vram_free_bytes": g.vram_bytes}) for g in laptop.gpus
    )})  # fmt: skip


def test_measured_costs_drive_the_trade_between_context_and_speed():
    gemma, laptop = GEMMA, _free_laptop()
    measured = _calibrated(*LAPTOP)
    # The estimates match what was measured there: Gemma whole 32.0 tok/s, 45 of 48 layers 23.5.
    whole = assign(laptop, Catalog([gemma]), "g", "Q4_0", Preferences(max_context=16_384), measured)
    assert whole.placement is Placement.GPU and whole.est_decode_tps_empty == pytest.approx(32.0, rel=0.05)
    # 32K for agent work moves one layer to the CPU: ~9% slower there, so it is taken.
    wide = assign(laptop, Catalog([gemma]), "g", "Q4_0", Preferences(), measured)
    assert (wide.placement, wide.context) == (Placement.SPLIT, 32_768)
    # Where each token crossing between GPU and CPU costs 5 ms more, the same 32K costs
    # more than AGENT_CONTEXT_COST: the model stays whole on the GPU.
    pools = _calibrated(*LAPTOP[:3])
    parts = (pools.gpu_token_seconds or 0) + 7e9 * (0.9 / (pools.gpu_bandwidth_gbs * 1e9) + 0.1 / (pools.cpu_bandwidth_gbs * 1e9))
    costly = _calibrated(*LAPTOP[:3], _timed("split", 7e9, 1 / (parts + 0.005), gpu_share=0.9))
    kept = assign(laptop, Catalog([gemma]), "g", "Q4_0", Preferences(), costly)
    assert (kept.placement, kept.context) == (Placement.GPU, 16_384)


def test_a_split_prompt_is_read_by_the_gpu_whole():
    """Gemma 4 12B with 3 of 48 layers in RAM read prompts at 1,047 tok/s where Qwen3.5 9B
    whole on the GPU read 1,693: llama.cpp copies the layers kept in RAM to the GPU batch
    by batch. Counting those layers at the CPU's speed estimated ~290."""
    gpu = LAPTOP[1].model_copy(update={"active_params_b": 8.954, "prefill_tps": 1692.8})
    cpu = LAPTOP[2].model_copy(update={"active_params_b": 1.72, "prefill_tps": 158.2})
    split = LAPTOP[3].model_copy(update={
        "active_params_b": 11.907, "prefill_tps": 1046.6, "ram_weight_bytes": int(6.976e9 * 3 / 48),
    })  # fmt: skip
    measured = _calibrated(LAPTOP[0], gpu, cpu, split)
    per_gb = measured.split_prompt_seconds_per_gb
    assert per_gb == pytest.approx(0.39e-3, rel=0.05)  # ~5 GB/s per 512-token batch
    wide = assign(_free_laptop(), Catalog([GEMMA]), "g", "Q4_0", Preferences(), measured)
    assert wide.placement is Placement.SPLIT
    in_ram = ram_weight_bytes(GEMMA, "Q4_0", wide.gpu_layers)
    gpu_rate = measured.gpu_prefill_rate or 0
    assert wide.est_prefill_tps == pytest.approx(1 / (GEMMA.active_b / gpu_rate + in_ram / 1e9 * per_gb))
    assert (wide.est_prefill_tps or 0) > 900
    # Not measured yet (no split, or one from before RAM bytes were kept): unknown, not a guess.
    for calibration in (_calibrated(LAPTOP[0], gpu, cpu), _calibrated(LAPTOP[0], gpu, cpu, LAPTOP[3])):
        unknown = assign(_free_laptop(), Catalog([GEMMA]), "g", "Q4_0", Preferences(), calibration)
        assert unknown.placement is Placement.SPLIT and unknown.est_prefill_tps is None


def test_results_from_before_the_output_layer_was_counted_count_for_nothing(tmp_path: Path):
    """They ran one more layer in RAM than planned (`-ngl` of every layer left layer 0 on the
    CPU): a "gpu" result was a split. Kept as history; the pools are measured again."""
    old = [r.model_copy(update={"layers_as_planned": False}) for r in LAPTOP]
    assert _calibrated(*old).gpu_bandwidth_gbs is None and _calibrated(*old).counted() == ()
    profile = load_profile("laptop_rtx4060_intel_16gb")
    store = CalibrationStore(tmp_path / "calibration.json")
    fitted = Calibration(fingerprint=fingerprint(profile), results=tuple(old), gpu_bandwidth_gbs=213.0, gpu_source_bytes=1)
    store.path.write_text(json.dumps({"version": 3, "machines": {fitted.fingerprint: json.loads(fitted.model_dump_json())}}))
    loaded = store.load(profile)
    assert loaded is not None and loaded.gpu_bandwidth_gbs is None and loaded.gpu_source_bytes == 0
    assert len(loaded.results) == 4  # history stays
    assert store.add(profile, LAPTOP[1]).gpu_bandwidth_gbs is not None


def test_uncalibrated_plans_say_so(catalog: Catalog):
    result = plan(load_profile("laptop_i7_mx150_nouveau"), catalog)
    assert "estimate.unmeasured" in {n.code for n in result.notes}


def test_cpu_prefill_guess_scales_with_cores_and_instruction_set():
    laptop = load_profile("laptop_i7_mx150_nouveau")  # 4 cores, AVX2
    workstation = load_profile("workstation_rtx4090_64gb")  # 16 cores, AVX-512
    assert cpu_speed(laptop).prefill_rate == pytest.approx(60.0)
    assert cpu_speed(workstation).prefill_rate == pytest.approx(16 * 15 * 1.5)


# --- the benchmark itself ---------------------------------------------------------------


def test_measure_uses_medians_after_a_warm_up():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append(body)
        assert body["cache_prompt"] is False and body["ignore_eos"] is True
        long = len(body["prompt"]) > 200
        n = len(calls)
        timings = {
            "prompt_n": 1000 if long else 10,
            "prompt_per_second": 20.0 + n,
            "predicted_n": body["n_predict"],
            "predicted_per_second": (4.0 if long else 6.0) + n / 100,
        }
        return httpx.Response(200, json={"timings": timings})

    steps = []
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        speeds = measure(client, "http://x", long_prompt_tokens=1024, generate=40, rounds=2, on_gpu=True, on_step=steps.append)
    assert len(calls) == 2 + 2 + 2  # warm-up (short, and long: on a GPU), short, long
    assert calls[0]["n_predict"] == 8
    assert len(calls[1]["prompt"]) > 200  # a GPU builds its batch kernels here, not in a measured run
    assert speeds.short_context == pytest.approx(10 + 20)
    assert speeds.long_context == pytest.approx(1000 + 20)
    assert speeds.short_decode_tps == pytest.approx(6.035)  # median of runs 3 and 4
    assert speeds.long_decode_tps == pytest.approx(4.055)
    assert speeds.prefill_tps == pytest.approx(25.5)
    assert steps[0] == "warm-up" and len(steps) == 5


def test_on_the_cpu_the_warm_up_is_short():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        timings = {"prompt_n": 10, "prompt_per_second": 20.0, "predicted_n": 8, "predicted_per_second": 5.0}
        return httpx.Response(200, json={"timings": timings})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        measure(client, "http://x", long_prompt_tokens=1024, generate=8, rounds=1)
    assert len(calls) == 1 + 1 + 1  # nothing to build on a CPU: no long warm-up


def test_filler_prompt_is_long_and_varied():
    text = filler_prompt(1024)
    sentences = text.split(". ")
    assert 55 <= len(sentences) <= 65
    assert len({s.split(":", 1)[1] for s in sentences}) > 40  # not one sentence repeated
    assert filler_prompt(1024, salt=1) != text
