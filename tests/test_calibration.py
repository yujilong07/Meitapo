from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import load_profile

from meitapo.calibration import BenchResult, Calibration, CalibrationStore, fingerprint
from meitapo.catalog import Catalog
from meitapo.catalog.estimate import active_bytes_per_token, kv_cost_bytes_per_token
from meitapo.engines.bench import filler_prompt, measure
from meitapo.hardware.types import GiB
from meitapo.planner import plan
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
        prompt_tokens=1400, prefill_tps=15.0,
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
    kv_working = kv_cost_bytes_per_token(model) * min(WORKING_CONTEXT, main.context)
    expected = 1 / PoolSpeed(WEIGHT_GBS, ATTENTION_GBS, 60.0).decode_seconds(
        active_bytes_per_token(model, main.quant), kv_working
    )
    assert main.est_decode_tps == pytest.approx(expected)
    assert main.est_prefill_tps == pytest.approx(60.0 / model.active_b)
    assert "estimate.calibrated" in {n.code for n in result.notes}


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
    assert len(set(s.split(":", 1)[1] for s in sentences)) > 40  # not one sentence repeated
    assert filler_prompt(1024, salt=1) != text
