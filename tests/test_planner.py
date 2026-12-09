from __future__ import annotations

import pytest
from conftest import RUNNABLE_PROFILES, load_profile

from meitapo.calibration import Calibration
from meitapo.catalog import Catalog
from meitapo.catalog.estimate import model_quant_quality
from meitapo.catalog.spec import ModelSpec
from meitapo.hardware.types import Backend, CpuInfo, GiB, HardwareProfile, MemoryInfo
from meitapo.planner import (
    Assignment,
    GuardMode,
    NoFeasiblePlan,
    Placement,
    Preferences,
    ReviewerMode,
    RuntimePlan,
    SpeedPreference,
    assign,
    plan,
)
from meitapo.planner.planner import AGENT_CONTEXT_COST, SHARES, SPEED_FLOOR_TPS, raised_reserve, ram_reserve, threads_for


def _loaded(result: RuntimePlan) -> list[Assignment]:
    return [a for a in (result.main, result.guard, result.reviewer) if a is not None]


def _codes(result: RuntimePlan) -> set[str]:
    return {note.code for note in result.notes}


@pytest.mark.parametrize("name", RUNNABLE_PROFILES)
def test_plan_invariants(name: str, catalog: Catalog):
    profile = load_profile(name)
    prefs = Preferences()
    result = plan(profile, catalog, prefs)
    loaded = _loaded(result)

    # Everything loaded together fits the memory budget.
    gpu_used = sum(a.gpu_bytes for a in loaded)
    ram_used = sum(a.cpu_bytes for a in loaded) + (gpu_used if profile.unified_memory else 0)
    assert gpu_used <= result.gpu_budget_bytes
    assert ram_used <= result.ram_budget_bytes

    for a in loaded:
        model = catalog.get(a.model_id)
        assert a.context <= model.context_max
        assert a.est_decode_tps >= SPEED_FLOOR_TPS
        assert a.total_layers == model.layers
        if a.placement is Placement.GPU:
            assert a.gpu_layers == a.total_layers and a.backend is not None
        elif a.placement is Placement.SPLIT and a.cpu_expert_layers:  # MoE: every layer, some experts in RAM
            assert a.gpu_layers == a.total_layers and a.cpu_expert_layers <= a.total_layers and a.backend is not None
        elif a.placement is Placement.SPLIT:
            assert 0 < a.gpu_layers < a.total_layers and a.backend is not None
        else:
            assert a.gpu_layers == 0 and a.gpu_bytes == 0 and a.backend is None

    assert prefs.min_context <= result.main.context <= prefs.max_context
    assert (result.guard is not None) == (result.guard_mode is GuardMode.DEDICATED)
    assert (result.reviewer is not None) == (result.reviewer_mode is ReviewerMode.CROSS_MODEL)
    if result.reviewer is not None:
        assert catalog.get(result.reviewer.model_id).family != catalog.get(result.main.model_id).family


def test_unusable_gpu_means_cpu_only(catalog: Catalog):
    result = plan(load_profile("laptop_i7_mx150_nouveau"), catalog)
    assert result.gpu_budget_bytes == 0
    assert all(a.placement is Placement.CPU for a in _loaded(result))
    assert "gpu.none_usable" in _codes(result)
    assert catalog.get(result.main.model_id).params_b <= 8.2


def test_proprietary_driver_puts_the_small_gpu_to_work(catalog: Catalog):
    # Compared at the same context: with the GPU the plan may also buy a longer one with
    # some speed (agent_context), which the CPU-only plan cannot afford.
    same = Preferences(agent_context=Preferences().preferred_context)
    with_nouveau = plan(load_profile("laptop_i7_mx150_nouveau"), catalog, same)
    with_nvidia = plan(load_profile("laptop_i7_mx150_nvidia"), catalog, same)
    assert with_nvidia.gpu_budget_bytes > 0
    assert any(a.gpu_layers > 0 for a in _loaded(with_nvidia))
    # The GPU buys either a stronger model at the target speed or the same one faster.
    stronger = catalog.get(with_nvidia.main.model_id).score > catalog.get(with_nouveau.main.model_id).score
    assert stronger or with_nvidia.main.est_decode_tps >= with_nouveau.main.est_decode_tps


@pytest.mark.parametrize("name", ["desktop_rtx3060_32gb", "workstation_rtx4090_64gb", "server_2x_rtx3090_128gb"])
def test_strong_gpus_hold_every_layer_of_the_main_model(name: str, catalog: Catalog):
    # Whole, or (a MoE model bigger than the cards) all but some layers' experts.
    result = plan(load_profile(name), catalog)
    assert result.main.gpu_layers == result.main.total_layers
    assert result.main.backend is Backend.CUDA
    assert catalog.get(result.main.model_id).params_b >= 11


def test_two_gpus_pool_their_memory(catalog: Catalog):
    assert plan(load_profile("server_2x_rtx3090_128gb"), catalog).gpu_budget_bytes > 40 * GiB


def test_cross_model_reviewer_when_there_is_room(catalog: Catalog):
    # (The 2x RTX 3090 server now fills its cards with a 122B MoE model: no room.)
    result = plan(load_profile("macbook_m3_max_64gb"), catalog)
    assert result.reviewer_mode is ReviewerMode.CROSS_MODEL


def test_apple_silicon_runs_on_metal_from_unified_memory(catalog: Catalog):
    result = plan(load_profile("macbook_m3_max_64gb"), catalog)
    assert "memory.unified" in _codes(result)
    assert result.main.placement is Placement.GPU
    assert result.main.backend is Backend.METAL


def test_low_memory_keeps_a_usable_context_and_drops_the_guard_model(catalog: Catalog):
    result = plan(load_profile("laptop_cpu_only_8gb"), catalog)
    assert result.main.context >= Preferences().min_context
    assert result.guard_mode in (GuardMode.SHARED, GuardMode.RULES)


def test_nothing_fits_raises(catalog: Catalog):
    with pytest.raises(NoFeasiblePlan):
        plan(load_profile("sbc_arm_2gb"), catalog)


def test_speed_preference_trades_strength_for_speed(catalog: Catalog):
    profile = load_profile("laptop_i7_mx150_nouveau")
    fast, balanced, quality = (
        plan(profile, catalog, Preferences(speed=s)).main
        for s in (SpeedPreference.FAST, SpeedPreference.BALANCED, SpeedPreference.QUALITY)
    )

    def strength(a: Assignment) -> float:
        model = catalog.get(a.model_id)
        return model.score * model_quant_quality(model, a.quant)

    assert strength(fast) <= strength(balanced) <= strength(quality)
    assert strength(fast) < strength(quality)
    assert fast.est_decode_tps >= balanced.est_decode_tps >= quality.est_decode_tps


@pytest.mark.parametrize("name", RUNNABLE_PROFILES)
def test_alternatives_are_other_preferences_with_other_choices(name: str, catalog: Catalog):
    result = plan(load_profile(name), catalog)
    assert SpeedPreference.BALANCED not in result.alternatives
    for alt in result.alternatives.values():
        assert (alt.model_id, alt.quant) != (result.main.model_id, result.main.quant)


def test_a_slow_machine_is_offered_a_stronger_but_slower_option(catalog: Catalog):
    result = plan(load_profile("laptop_i7_mx150_nouveau"), catalog)
    quality = result.alternatives[SpeedPreference.QUALITY]
    assert catalog.get(quality.model_id).score > catalog.get(result.main.model_id).score
    assert quality.est_decode_tps < result.main.est_decode_tps


def test_guard_is_never_a_second_copy_of_the_main_model(catalog: Catalog):
    for name in RUNNABLE_PROFILES:
        result = plan(load_profile(name), catalog)
        if result.guard is not None:
            assert result.guard.model_id != result.main.model_id, name


def test_spare_ram_never_grows_the_context(catalog: Catalog):
    # Seen: a context grown into all free RAM got the model killed when the browser grew.
    # The context agent work needs is paid for within the share set aside for models;
    # leftover RAM never pays for more.
    big_cpu_box = HardwareProfile(
        os="linux",
        cpu=CpuInfo(name="test", arch="x86_64", physical_cores=16, logical_cores=32),
        memory=MemoryInfo(total_bytes=256 * GiB, available_bytes=240 * GiB),
    )
    assert plan(big_cpu_box, catalog).main.context == Preferences().agent_context
    mac = plan(load_profile("macbook_m3_max_64gb"), catalog)  # unified: the GPU's memory is RAM
    assert mac.main.context == Preferences().agent_context


def test_a_moe_model_keeps_only_experts_on_the_cpu(catalog: Catalog):
    """--n-cpu-moe: every layer on a 12 GB card, the experts of some in RAM. A token reads
    a few experts, so this beats leaving whole layers on the CPU (measured on an RTX 4060
    Laptop, gpt-oss-20b at the same VRAM: 30 tok/s against 27.5)."""
    desktop = load_profile("desktop_rtx3060_32gb")
    moe = catalog.get("qwen3.5-35b-a3b")
    experts = assign(desktop, catalog, moe.id, "Q4_K_M")
    assert experts.placement is Placement.SPLIT and experts.gpu_layers == experts.total_layers
    assert 0 < experts.cpu_expert_layers < experts.total_layers
    assert experts.gpu_bytes <= plan(desktop, catalog).gpu_budget_bytes
    # Without the experts' bytes from a header: whole layers only, and slower.
    unknown = Catalog([m.model_copy(update={"expert_size_gb": {}}) if m.id == moe.id else m for m in catalog])
    layers = assign(desktop, unknown, moe.id, "Q4_K_M", Preferences(preferred_context=experts.context))
    assert layers.cpu_expert_layers == 0 and layers.gpu_layers < layers.total_layers
    assert experts.est_decode_tps > layers.est_decode_tps


def test_a_moe_model_that_fits_stays_whole_on_the_gpu(catalog: Catalog):
    a = assign(load_profile("workstation_rtx4090_64gb"), catalog, "gpt-oss-20b", "MXFP4")
    assert a.placement is Placement.GPU and a.cpu_expert_layers == 0


def test_spare_gpu_memory_grows_the_context(catalog: Catalog):
    small = Catalog([catalog.get("gpt-oss-20b")])  # it takes up to 128K
    result = plan(load_profile("workstation_rtx4090_64gb"), small)
    assert result.main.placement == Placement.GPU
    assert result.main.context == Preferences().max_context
    assert result.main.cpu_bytes == plan(
        load_profile("workstation_rtx4090_64gb"), small, Preferences(max_context=Preferences().preferred_context)
    ).main.cpu_bytes  # the longer context costs no RAM


def test_agent_work_gets_a_longer_context_when_it_costs_little_speed():
    # Gemma 4 12B on an 8 GB laptop GPU (DeskFlow): 16K left ~5K for the work. 32K moves
    # one layer to the CPU, ~10% slower: worth it. 64K would cost more: not taken.
    gemma = ModelSpec(
        id="g", name="G", family="gemma", params_b=11.9, layers=48, kv_heads=1, head_dim=512, context_max=262144,
        quants=("Q4_0",), file_size_gb={"Q4_0": 6.98}, swa_layers=40, swa_window=1024, swa_kv_heads=8,
        swa_head_dim=256, roles=("main",),
    )  # fmt: skip
    laptop = load_profile("laptop_rtx4060_intel_16gb")  # recorded with a model loaded: its GPU is free here
    laptop = laptop.model_copy(update={"gpus": tuple(
        g.model_copy(update={"vram_free_bytes": g.vram_bytes}) for g in laptop.gpus
    )})  # fmt: skip
    narrow = assign(laptop, Catalog([gemma]), "g", "Q4_0", Preferences(agent_context=16_384), None)
    wide = assign(laptop, Catalog([gemma]), "g", "Q4_0", Preferences(), None)
    assert narrow.context == 16_384 and wide.context == 32_768
    assert wide.est_decode_tps >= narrow.est_decode_tps * AGENT_CONTEXT_COST
    assert wide.cpu_bytes + wide.gpu_bytes <= narrow.cpu_bytes + narrow.gpu_bytes + 1 * GiB


@pytest.mark.parametrize(
    ("total_gib", "reserve_gib"),
    [(2, 1), (8, 2), (16, 4), (32, 8), (128, 8)],  # half of a tiny board; a quarter; at most 8
)
def test_ram_kept_for_other_programs(total_gib: int, reserve_gib: float):
    profile = load_profile("laptop_cpu_only_8gb").model_copy(
        update={"memory": MemoryInfo(total_bytes=total_gib * GiB, available_bytes=total_gib * GiB)}
    )
    assert ram_reserve(profile) == reserve_gib * GiB


def test_a_machine_that_ran_out_of_memory_keeps_more_free(catalog: Catalog):
    profile = load_profile("laptop_i7_mx150_nouveau")
    usual = plan(profile, catalog)
    learned = Calibration(fingerprint="x", ram_reserve_bytes=ram_reserve(profile) + 2 * GiB)
    careful = plan(profile, catalog, calibration=learned)
    assert careful.ram_budget_bytes == usual.ram_budget_bytes - 2 * GiB
    assert "memory.reserve_learned" in _codes(careful) and "memory.reserve_learned" not in _codes(usual)


def test_disk_shortage_is_reported(catalog: Catalog):
    profile = load_profile("laptop_i7_mx150_nouveau").model_copy(update={"disk_free_bytes": 100 * 1024**2})
    assert "disk.insufficient" in _codes(plan(profile, catalog))


def test_each_memory_shortage_keeps_more_free_up_to_half_of_ram():
    profile = load_profile("laptop_i7_mx150_nouveau")  # 15.5 GiB
    reserves = [ram_reserve(profile)]
    for _ in range(6):
        learned = Calibration(fingerprint="x", ram_reserve_bytes=reserves[-1])
        reserves.append(raised_reserve(profile, learned))
    assert reserves == sorted(reserves) and reserves[1] > reserves[0]
    assert reserves[-1] == profile.memory.total_bytes // 2


def test_sliding_window_layers_leave_room_for_a_long_context():
    # Gemma 4 12B: 40 of 48 layers keep a 1024-token window. Counted as full layers,
    # the cache for 32K would be ~13 GiB; it is ~0.5 GiB (measured on llama.cpp).
    base = dict(
        id="g", name="G", family="gemma", params_b=11.9, layers=48, kv_heads=8, head_dim=512,
        context_max=262144, quants=("Q4_0",), file_size_gb={"Q4_0": 6.98},
    )  # fmt: skip
    windowed = base | dict(kv_heads=1, swa_layers=40, swa_window=1024, swa_kv_heads=8, swa_head_dim=256)
    rtx3060 = load_profile("desktop_rtx3060_32gb")
    before = assign(rtx3060, Catalog([ModelSpec(**base)]), "g", "Q4_0", Preferences(), None)
    after = assign(rtx3060, Catalog([ModelSpec(**windowed)]), "g", "Q4_0", Preferences(), None)
    assert after.placement is Placement.GPU and after.context > before.context
    assert after.kv_cache_type == "f16"  # room enough for the exact cache
    with pytest.raises(ValueError, match="swa_window"):
        ModelSpec(**base | dict(swa_layers=40))


@pytest.mark.parametrize("name", ["laptop_rtx4060_intel_16gb", "macbook_m3_max_64gb", "laptop_cpu_only_8gb", "server_2x_rtx3090_128gb"])
def test_a_part_of_the_machine_caps_what_models_take(name: str, catalog: Catalog):
    """The owner's case: 16 GB of RAM and 8 GB of GPU memory, and other programs to run.
    Models never take more than the user's share, on any machine; a smaller share never
    gives a stronger model."""
    profile = load_profile(name)
    vram = sum(g.vram_bytes or 0 for g in profile.gpus if g.usable)
    scores = []
    for share in SHARES:
        try:
            result = plan(profile, catalog, Preferences(share=share))
        except NoFeasiblePlan:
            assert share < 100
            scores.append(-1.0)
            continue
        assert result.ram_budget_bytes <= profile.memory.total_bytes * share // 100
        assert result.gpu_budget_bytes <= max(vram, profile.memory.total_bytes) * share // 100
        loaded = _loaded(result)
        assert sum(a.cpu_bytes for a in loaded) <= result.ram_budget_bytes
        assert sum(a.gpu_bytes for a in loaded) <= result.gpu_budget_bytes
        assert ("memory.share" in _codes(result)) == (share < 100)
        scores.append(catalog.get(result.main.model_id).score)
    assert scores == sorted(scores, reverse=True)


def test_a_share_of_the_cores_is_at_least_one():
    assert [threads_for(8, s) for s in SHARES] == [8, 6, 4, 2]
    assert threads_for(1, 25) == 1 and threads_for(4, 25) == 1


def test_a_part_of_the_cores_reads_prompts_slower_and_never_writes_faster(catalog: Catalog):
    """Prompts are compute: fewer cores, slower. Writing is memory reads: not scaled (measured
    on an i5-12450H, half of the threads kept most of the speed)."""
    from meitapo.planner import assign

    profile = load_profile("laptop_cpu_only_8gb")
    full = plan(profile, catalog).main
    quarter = assign(profile, catalog, full.model_id, full.quant, Preferences(share=25))
    whole = assign(profile, catalog, full.model_id, full.quant, Preferences())
    assert quarter.est_prefill_tps is not None and whole.est_prefill_tps is not None
    assert quarter.est_prefill_tps < whole.est_prefill_tps
    assert quarter.est_decode_tps <= whole.est_decode_tps


@pytest.mark.parametrize("name", ["workstation_rtx4090_64gb", "server_2x_rtx3090_128gb", "macbook_m3_max_64gb"])
def test_the_work_gets_its_context_before_the_helpers(name: str, catalog: Catalog):
    # Seen: Gemma 4 31B on a 24 GB GPU kept 16K (about 5K for the work) because the
    # guard and reviewer took the memory first.
    result = plan(load_profile(name), catalog)
    assert result.main.context >= Preferences().agent_context


def test_an_installed_model_is_kept_over_a_download_that_gains_little(catalog: Catalog):
    """Gemma 4 12B from Ollama (Q4_0) was installed, and the setup recommended downloading
    Gemma 4 12B Q4_K_M: 7 GB for the same model. A download is recommended only when it
    is DOWNLOAD_GAIN times as strong as what the user has."""
    gemma = catalog.get("gemma-4-12b-it")
    qat = gemma.model_copy(update={"id": "gemma4-12b-it-qat", "quants": ("Q4_0",), "file_size_gb": {"Q4_0": 7.0}})
    merged = Catalog([*catalog, qat])
    profile = load_profile("desktop_rtx3060_32gb")
    assert plan(profile, merged).main.model_id == "gemma-4-12b-it"  # nothing installed: the best
    kept = plan(profile, merged, installed=frozenset({("gemma4-12b-it-qat", "Q4_0")})).main
    assert (kept.model_id, kept.quant) == ("gemma4-12b-it-qat", "Q4_0")
    # A small model installed does not hold back a much stronger one.
    small = plan(profile, merged, installed=frozenset({("qwen3.5-2b", "Q4_K_M")})).main
    assert small.model_id == "gemma-4-12b-it"
