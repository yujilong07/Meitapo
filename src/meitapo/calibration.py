"""Measured speeds of this machine, which replace the planner's guesses.

A benchmark measures generation at a short and at a long context, and prompt
processing at the long one. Fitting  t(context) = t0 + k * context  to the
two generation points separates the two costs of a token:
    t0 -> weight bandwidth     = active bytes per token / t0
    k  -> attention bandwidth  = KV bytes per context token / k   (f16-equivalent bytes)
and prompt speed gives the prefill rate (billion params x tokens/s).
Those three numbers predict every other model on the same hardware.
Measurements from bigger models take precedence: they are less distorted
by fixed per-token overhead.

`meitapo bench --tune` also finds the engine settings that are fastest here
(EngineFlags; flash attention alone changes speed by ~50% on some CPUs, in
either direction) and keeps them per kind of placement and KV cache.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from meitapo.hardware.types import GiB, HardwareProfile
from meitapo.paths import data_dir


class EngineFlags(BaseModel):
    """llama-server settings whose best value depends on the machine."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    flash_attn: Literal["auto", "on", "off"] = "auto"
    threads_batch: int | None = None  # threads for prompt processing; None: as many as for generation

    def describe(self, threads: int) -> str:
        return f"flash attention {self.flash_attn}, {self.threads_batch or threads} threads for prompts"


def flags_key(placement: str, kv_cache_type: str) -> str:
    """Tuned settings apply to runs like the one they were found with."""
    return f"{placement}:{kv_cache_type}"


class BenchResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    model_id: str
    quant: str
    placement: str  # "cpu" | "gpu" | "split"
    gpu_layers: int
    cpu_expert_layers: int = 0  # MoE: layers whose experts stayed on the CPU
    threads: int
    active_bytes_per_token: int
    active_params_b: float
    kv_cache_type: str
    kv_bytes_per_token: float  # f16 KV reads each token of context adds, between the two contexts measured
    short_context: float  # average context while generating, short run
    short_decode_tps: float
    long_context: float
    long_decode_tps: float
    prompt_tokens: int
    prefill_tps: float
    flags: EngineFlags = EngineFlags()  # the settings it ran with
    measured_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @property
    def _slope(self) -> float | None:
        """Extra seconds per generated token, per token of context."""
        span = self.long_context - self.short_context
        if span <= 0:
            return None
        k = (1 / self.long_decode_tps - 1 / self.short_decode_tps) / span
        return k if k > 0 else None  # noise can make the long run look faster

    @property
    def weight_bandwidth_gbs(self) -> float:
        k = self._slope or 0.0
        t0 = 1 / self.short_decode_tps - k * self.short_context
        return self.active_bytes_per_token / max(t0, 1e-6) / 1e9

    @property
    def attention_bandwidth_gbs(self) -> float | None:
        k = self._slope
        return self.kv_bytes_per_token / k / 1e9 if k else None

    @property
    def prefill_rate(self) -> float:
        return self.prefill_tps * self.active_params_b


class Calibration(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    fingerprint: str
    cpu_bandwidth_gbs: float | None = None
    cpu_attention_gbs: float | None = None
    cpu_prefill_rate: float | None = None
    gpu_bandwidth_gbs: float | None = None
    gpu_attention_gbs: float | None = None
    gpu_prefill_rate: float | None = None
    # Active bytes per token of the model each pool's figures came from.
    cpu_source_bytes: int = 0
    gpu_source_bytes: int = 0
    results: tuple[BenchResult, ...] = ()
    flags: dict[str, EngineFlags] = {}  # the fastest settings found here, by flags_key
    # RAM to keep free for other programs, raised each time a model ran out of memory here.
    ram_reserve_bytes: int | None = None

    def flags_for(self, placement: str, kv_cache_type: str) -> EngineFlags | None:
        return self.flags.get(flags_key(placement, kv_cache_type))

    def with_result(self, r: BenchResult) -> Calibration:
        """Add a result; it calibrates its pool unless a bigger model already did.
        A split placement mixes both pools, so it is recorded but not used."""
        update: dict[str, object] = {"results": (*self.results, r)}
        if r.placement in ("cpu", "gpu"):
            pool = r.placement
            if r.active_bytes_per_token >= getattr(self, f"{pool}_source_bytes"):
                update |= {
                    f"{pool}_bandwidth_gbs": r.weight_bandwidth_gbs,
                    f"{pool}_attention_gbs": r.attention_bandwidth_gbs,
                    f"{pool}_prefill_rate": r.prefill_rate,
                    f"{pool}_source_bytes": r.active_bytes_per_token,
                }
        return self.model_copy(update=update)

    def calibrates(self, r: BenchResult) -> bool:
        """Whether this result is the one the calibration currently uses."""
        pool = r.placement
        return pool in ("cpu", "gpu") and getattr(self, f"{pool}_source_bytes") == r.active_bytes_per_token


def fingerprint(profile: HardwareProfile) -> str:
    """Identifies the hardware a calibration belongs to (not the free memory)."""
    parts = [profile.os, profile.cpu.name, profile.cpu.arch, str(profile.cpu.physical_cores)]
    parts.append(str(round(profile.memory.total_bytes / GiB)))
    parts += sorted(f"{g.name}:{g.vram_bytes}:{','.join(g.backends)}" for g in profile.gpus if g.usable)
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


class _File(BaseModel):
    version: int = 3
    machines: dict[str, Calibration] = {}


class CalibrationStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or data_dir() / "calibration.json"

    def _read(self) -> _File:
        if not self.path.exists():
            return _File()
        try:
            return _File.model_validate_json(self.path.read_text())
        except ValueError:
            return _File()  # an older or damaged file: start over (bench again to refill)

    def load(self, profile: HardwareProfile) -> Calibration | None:
        return self._read().machines.get(fingerprint(profile))

    def add(self, profile: HardwareProfile, result: BenchResult) -> Calibration:
        key = fingerprint(profile)
        return self._update(key, lambda c: c.with_result(result))

    def set_flags(self, profile: HardwareProfile, placement: str, kv_cache_type: str, flags: EngineFlags) -> Calibration:
        key = fingerprint(profile)
        return self._update(key, lambda c: c.model_copy(update={"flags": c.flags | {flags_key(placement, kv_cache_type): flags}}))

    def set_ram_reserve(self, profile: HardwareProfile, reserve: int) -> Calibration:
        key = fingerprint(profile)
        return self._update(key, lambda c: c.model_copy(update={"ram_reserve_bytes": reserve}))

    def _update(self, key: str, change: Callable[[Calibration], Calibration]) -> Calibration:
        data = self._read()
        updated = change(data.machines.get(key, Calibration(fingerprint=key)))
        data.machines[key] = updated
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data.model_dump_json(indent=2))
        tmp.replace(self.path)
        return updated
