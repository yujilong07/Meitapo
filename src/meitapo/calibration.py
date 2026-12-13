"""Measured speeds of this machine, which replace the planner's guesses.

A benchmark measures generation at a short and at a long context, and prompt
processing at the long one. Fitting  t(context) = t0 + k * context  to the
two generation points separates the two costs of a token:
    t0 -> weight bandwidth     = active bytes per token / t0
    k  -> attention bandwidth  = KV bytes per context token / k   (f16-equivalent bytes)
and prompt speed gives the prefill rate (billion params x tokens/s).
Those numbers predict every other model on the same hardware.

A token also costs a fixed time whatever the model's size (launching the GPU's kernels,
synchronising threads): Qwen3 1.7B and Gemma 4 12B on one laptop GPU read their weights at
164 and 223 GB/s by t0 alone, because 2 ms of each token is not reading. Once models of
different sizes ran on a pool, the line  t0 = fixed + bytes / bandwidth  through them
separates the two; until then the biggest model's t0 is all bandwidth (it is the least
distorted). A model split between GPU and CPU pays a little more again (each token crosses
between them): the median of what measured splits took beyond their two parts.

`meitapo bench --tune` also finds the engine settings that are fastest here
(EngineFlags; flash attention alone changes speed by ~50% on some CPUs, in
either direction) and keeps them per kind of placement and KV cache.
"""

from __future__ import annotations

import hashlib
import statistics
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


# A pool's fixed cost per token is fitted from models at least this many times apart in size.
SIZE_SPREAD = 2.0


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
    # Share of the weights a token reads that lie on the GPU (a split's layers, less the
    # experts kept in RAM). None for results recorded before it was kept.
    gpu_share: float | None = None
    # Weight bytes of the layers kept in RAM (a split); None for results recorded before it was kept.
    ram_weight_bytes: int | None = None
    # False for results from before Meitapo counted llama.cpp's output layer in -ngl: they
    # ran one more layer in RAM than planned (a "gpu" result was a split), so they are kept
    # as history and count for nothing.
    layers_as_planned: bool = False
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
    def token_seconds(self) -> float:
        """Seconds per generated token with no context in use (t0)."""
        return max(1 / self.short_decode_tps - (self._slope or 0.0) * self.short_context, 1e-6)

    @property
    def weight_bandwidth_gbs(self) -> float:
        """All of t0 counted as reading weights (no fixed cost per token)."""
        return self.active_bytes_per_token / self.token_seconds / 1e9

    @property
    def on_gpu(self) -> float | None:
        """Share of the weights read on the GPU (None: a split from before it was kept)."""
        return {"gpu": 1.0, "cpu": 0.0}.get(self.placement, self.gpu_share)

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
    # Fixed seconds per generated token on each pool, whatever the model's size; None until
    # models SIZE_SPREAD apart in size ran there (then the bandwidth comes from that line).
    cpu_token_seconds: float | None = None
    gpu_token_seconds: float | None = None
    # What a model split between the pools adds per token; None until a split was measured
    # with both pools measured alone.
    split_token_seconds: float | None = None
    # A split's prompt: the GPU reads all of it (llama.cpp copies the layers kept in RAM to
    # it, batch by batch), so a prompt token costs the GPU's time plus this many seconds
    # per GB kept in RAM. None until a split was measured with the GPU measured alone.
    split_prompt_seconds_per_gb: float | None = None
    # Active bytes per token of the biggest model measured on each pool.
    cpu_source_bytes: int = 0
    gpu_source_bytes: int = 0
    results: tuple[BenchResult, ...] = ()
    flags: dict[str, EngineFlags] = {}  # the fastest settings found here, by flags_key
    # RAM to keep free for other programs, raised each time a model ran out of memory here.
    ram_reserve_bytes: int | None = None

    def flags_for(self, placement: str, kv_cache_type: str) -> EngineFlags | None:
        return self.flags.get(flags_key(placement, kv_cache_type))

    def with_result(self, r: BenchResult) -> Calibration:
        """Add a result and fit the pools again from every result that counts (`_fit`)."""
        return self.model_copy(update={"results": (*self.results, r)}).refit()

    def refit(self) -> Calibration:
        """The figures fitted again from the results that count, none kept from before."""
        cleared: dict[str, object] = dict.fromkeys(_FITTED) | {"cpu_source_bytes": 0, "gpu_source_bytes": 0}
        return self.model_copy(update=cleared | _fit(self.results))

    def counted(self) -> tuple[BenchResult, ...]:
        """The results the figures come from (`BenchResult.layers_as_planned`)."""
        return tuple(r for r in self.results if r.layers_as_planned)

    def calibrates(self, r: BenchResult) -> bool:
        """Whether the calibration's figures come from this result (among others)."""
        if not r.layers_as_planned:
            return False
        if r.placement == "split":
            return r.gpu_share is not None and self.split_token_seconds is not None
        pool = r.placement
        if getattr(self, f"{pool}_token_seconds") is not None:  # a line through every size
            return True
        return getattr(self, f"{pool}_source_bytes") == r.active_bytes_per_token


_FITTED = (
    "cpu_bandwidth_gbs", "cpu_attention_gbs", "cpu_prefill_rate", "gpu_bandwidth_gbs", "gpu_attention_gbs",
    "gpu_prefill_rate", "cpu_token_seconds", "gpu_token_seconds", "split_token_seconds", "split_prompt_seconds_per_gb",
)  # fmt: skip


def _fit(results: tuple[BenchResult, ...]) -> dict[str, object]:
    """Each pool's figures from the models measured on it alone, then the split cost."""
    results = tuple(r for r in results if r.layers_as_planned)
    update: dict[str, object] = {}
    lines: dict[str, tuple[float, float]] = {}  # pool -> (fixed seconds, seconds per byte)
    for pool in ("cpu", "gpu"):
        alone = [r for r in results if r.placement == pool]
        if not alone:
            continue
        # The biggest model (the latest of equal ones) is the least distorted by fixed costs.
        biggest = max(reversed(alone), key=lambda r: r.active_bytes_per_token)
        line = _line([(r.active_bytes_per_token, r.token_seconds) for r in alone])
        fixed, per_byte = line or (0.0, 1 / (biggest.weight_bandwidth_gbs * 1e9))
        lines[pool] = (fixed, per_byte)
        update |= {
            f"{pool}_bandwidth_gbs": 1 / per_byte / 1e9,
            f"{pool}_token_seconds": fixed if line else None,
            f"{pool}_attention_gbs": biggest.attention_bandwidth_gbs,
            f"{pool}_prefill_rate": biggest.prefill_rate,
            f"{pool}_source_bytes": biggest.active_bytes_per_token,
        }
    splits = [r for r in results if r.placement == "split" and r.gpu_share is not None]
    if splits and len(lines) == 2:
        (cpu_fixed, cpu_byte), (gpu_fixed, gpu_byte) = lines["cpu"], lines["gpu"]
        beyond = [
            r.token_seconds - gpu_fixed - cpu_fixed
            - r.active_bytes_per_token * (r.gpu_share * gpu_byte + (1 - r.gpu_share) * cpu_byte)
            for r in splits if r.gpu_share is not None
        ]  # fmt: skip
        update["split_token_seconds"] = max(0.0, statistics.median(beyond))
    gpu_rate = update.get("gpu_prefill_rate")
    copied = [r for r in splits if r.ram_weight_bytes]
    if copied and isinstance(gpu_rate, float) and gpu_rate > 0:
        per_gb = [
            (1 / r.prefill_tps - r.active_params_b / gpu_rate) / (r.ram_weight_bytes / 1e9)
            for r in copied if r.ram_weight_bytes and r.prefill_tps > 0
        ]  # fmt: skip
        update["split_prompt_seconds_per_gb"] = max(0.0, statistics.median(per_gb))
    return update


def _line(points: list[tuple[int, float]]) -> tuple[float, float] | None:
    """Least squares  seconds = fixed + bytes * per_byte  through (bytes, seconds), when the
    sizes are SIZE_SPREAD apart and the line is physical (a fixed cost >= 0 and below every
    measured token, a positive cost per byte); else None."""
    sizes = [x for x, _ in points]
    if min(sizes) * SIZE_SPREAD > max(sizes):
        return None
    n = len(points)
    mean_x, mean_y = sum(sizes) / n, sum(y for _, y in points) / n
    spread = sum((x - mean_x) ** 2 for x in sizes)
    per_byte = sum((x - mean_x) * (y - mean_y) for x, y in points) / spread
    fixed = mean_y - per_byte * mean_x
    if per_byte <= 0 or not 0 <= fixed < min(y for _, y in points):
        return None
    return fixed, per_byte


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
        calibration = self._read().machines.get(fingerprint(profile))
        return calibration.refit() if calibration is not None else None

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
        updated = change(data.machines.get(key, Calibration(fingerprint=key)).refit())
        data.machines[key] = updated
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(data.model_dump_json(indent=2))
        tmp.replace(self.path)
        return updated
