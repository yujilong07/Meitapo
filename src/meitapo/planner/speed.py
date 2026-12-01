"""Memory-bandwidth estimates used to predict generation speed.

Generating one token streams every active weight through memory once, so
tokens/s ≈ effective bandwidth / active bytes per token. Until a real
benchmark runs (next module), bandwidth comes from spec tables or
conservative defaults scaled by a typical efficiency.
"""

from __future__ import annotations

from meitapo.hardware.types import GiB, GpuInfo, HardwareProfile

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


def cpu_bandwidth_gbs(profile: HardwareProfile) -> float:
    if profile.unified_memory:
        apple = next((g for g in profile.gpus if g.spec_bandwidth_gbs), None)
        if apple is not None:
            # CPU cores alone cannot saturate the unified memory bus.
            return apple.spec_bandwidth_gbs * EFFICIENCY * 0.5  # type: ignore[operator]
    return _CPU_SPEC_GBS.get(profile.cpu.arch, 38.0) * EFFICIENCY


def gpu_bandwidth_gbs(gpu: GpuInfo) -> float:
    if gpu.spec_bandwidth_gbs:
        return gpu.spec_bandwidth_gbs * EFFICIENCY
    # Cards report slightly less than the advertised size (24 GB -> 23.99 GiB).
    advertised_gb = round((gpu.vram_bytes or 0) / GiB)
    for limit_gb, spec in _VRAM_TIERS_GBS:
        if advertised_gb < limit_gb:
            return spec * EFFICIENCY
    return _LARGEST_TIER_GBS * EFFICIENCY
