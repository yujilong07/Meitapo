"""Speed model used to predict how fast a model runs on a machine.

Generating one token reads every active weight once, plus the KV cache of
all the context so far, and costs a fixed time besides (launching kernels,
synchronising threads). So the time per token is

    t = fixed + active_bytes / weight_bandwidth + kv_bytes_in_context / attention_bandwidth

Attention is compute-heavy as well as memory-heavy, so on a CPU its
effective bandwidth is far below the weights' (measured on a 2017 laptop:
generation fell from 43 to 7 tok/s as context grew to 3,000 tokens).

Processing a prompt is compute-bound instead: tokens/s ≈ rate / active
parameters, where the rate (billion parameters x tokens per second) is a
property of the machine.

Until `meitapo bench` has measured this machine, the numbers come from spec
tables or conservative defaults, with no fixed cost (it needs models of two
sizes measured, calibration.py).
"""

from __future__ import annotations

from dataclasses import dataclass

from meitapo.calibration import Calibration
from meitapo.hardware.types import GiB, GpuInfo, HardwareProfile

# Speeds are quoted at this much context in use: an agent in the middle of a task.
WORKING_CONTEXT = 4_096

# Share of spec bandwidth that llama.cpp-style decoding typically reaches.
EFFICIENCY = 0.65

# Spec bandwidth assumed for system RAM when nothing better is known:
# dual-channel DDR4-2400 on x86, LPDDR4X-class on ARM. Desktops and servers
# are usually faster, so this errs on the slow side.
_CPU_SPEC_GBS = {"x86_64": 38.0, "arm64": 50.0}

# Discrete GPUs: VRAM size is a rough proxy for the card class, and so for
# its memory bandwidth (an MX150 has 2 GB and 48 GB/s; an RTX 4090, 24 GB and 1 TB/s).
_VRAM_TIERS_GBS = ((4, 50.0), (8, 150.0), (12, 270.0), (16, 360.0), (24, 500.0))
_LARGEST_TIER_GBS = 900.0

# Attention bandwidth as a share of weight bandwidth, when not measured.
# CPU: measured 0.2-0.4 on an i7-8550U; GPUs run attention far more efficiently.
DEFAULT_ATTENTION_SHARE = {"cpu": 0.25, "gpu": 0.5}

# Prompt processing on CPU, billion params x tokens/s per physical core with
# AVX2 (measured ~16 on an i7-8550U); AVX-512 and AMX cores do more.
_PREFILL_RATE_PER_CORE = 15.0


@dataclass(frozen=True)
class PoolSpeed:
    """How fast one memory pool (system RAM + CPU, or a GPU group) runs models."""

    weight_gbs: float  # effective bandwidth reading weights
    attention_gbs: float  # effective bandwidth reading the KV cache
    prefill_rate: float | None  # billion params x tokens/s; None = unknown
    token_seconds: float = 0.0  # fixed time per generated token when the pool works

    def decode_seconds(self, active_bytes: float, kv_bytes: float) -> float:
        return self.token_seconds + active_bytes / (self.weight_gbs * 1e9) + kv_bytes / (self.attention_gbs * 1e9)

    def prefill_seconds(self, active_params_b: float) -> float | None:
        return active_params_b / self.prefill_rate if self.prefill_rate else None


def cpu_speed(profile: HardwareProfile, calibration: Calibration | None = None) -> PoolSpeed:
    weight = _cpu_weight_gbs(profile)
    attention = weight * DEFAULT_ATTENTION_SHARE["cpu"]
    prefill = _cpu_prefill_rate(profile)
    fixed = 0.0
    if calibration:
        weight = calibration.cpu_bandwidth_gbs or weight
        attention = calibration.cpu_attention_gbs or weight * DEFAULT_ATTENTION_SHARE["cpu"]
        prefill = calibration.cpu_prefill_rate or prefill
        fixed = calibration.cpu_token_seconds or 0.0
    return PoolSpeed(weight, attention, prefill, fixed)


def gpu_speed(gpus: list[GpuInfo], calibration: Calibration | None = None) -> PoolSpeed:
    """Speed of a group of GPUs splitting a model by layers (the slowest sets the pace)."""
    weight = min(gpu_bandwidth_gbs(g) for g in gpus)
    prefill = None  # GPU compute varies too much to guess; measured by bench
    fixed = 0.0
    if calibration:
        weight = calibration.gpu_bandwidth_gbs or weight
        prefill = calibration.gpu_prefill_rate
        fixed = calibration.gpu_token_seconds or 0.0
    attention = (calibration.gpu_attention_gbs if calibration else None) or weight * DEFAULT_ATTENTION_SHARE["gpu"]
    return PoolSpeed(weight, attention, prefill, fixed)


def _cpu_weight_gbs(profile: HardwareProfile) -> float:
    if profile.unified_memory:
        apple = next((g for g in profile.gpus if g.spec_bandwidth_gbs), None)
        if apple is not None and apple.spec_bandwidth_gbs:
            # CPU cores alone cannot saturate the unified memory bus.
            return apple.spec_bandwidth_gbs * EFFICIENCY * 0.5
    return _CPU_SPEC_GBS.get(profile.cpu.arch, 38.0) * EFFICIENCY


def _cpu_prefill_rate(profile: HardwareProfile) -> float:
    features = set(profile.cpu.features)
    per_core = _PREFILL_RATE_PER_CORE
    if "amx" in features:
        per_core *= 3
    elif "avx512f" in features:
        per_core *= 1.5
    elif "avx2" not in features and profile.cpu.arch == "x86_64":
        per_core *= 0.3
    return per_core * profile.cpu.physical_cores


def gpu_bandwidth_gbs(gpu: GpuInfo) -> float:
    if gpu.spec_bandwidth_gbs:
        return gpu.spec_bandwidth_gbs * EFFICIENCY
    # Cards report slightly less than the advertised size (24 GB -> 23.99 GiB).
    advertised_gb = round((gpu.vram_bytes or 0) / GiB)
    for limit_gb, spec in _VRAM_TIERS_GBS:
        if advertised_gb < limit_gb:
            return spec * EFFICIENCY
    return _LARGEST_TIER_GBS * EFFICIENCY
