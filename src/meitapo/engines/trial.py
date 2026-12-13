"""Trying a faster llama.cpp build, decided by measuring, never by guessing.

Without the CUDA toolkit an NVIDIA GPU runs through Vulkan (decision 13). CUDA may be
faster, but its build and NVIDIA's runtime are ~700 MB, and on some cards Vulkan is
as fast. So Meitapo offers to try it (the download size and today's measured speed
shown), installs it next to the current build, measures both on the user's model,
keeps the faster one and removes the other download. The result is kept, so the offer
is made once.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from meitapo.calibration import Calibration
from meitapo.engines.bench import Speeds
from meitapo.engines.llamacpp import EngineInstall, Variant, cuda_runtimes, engines_dir
from meitapo.engines.tuning import step_seconds
from meitapo.hardware.types import Backend, HardwareProfile


class BuildSpeed(BaseModel):
    """How fast one build ran a model here."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    variant: Variant
    decode_tps: float  # generation, ~1K tokens of context
    prefill_tps: float  # reading a prompt
    step_seconds: float  # a typical agent step (tuning.py): what decides

    @classmethod
    def of(cls, variant: Variant, speeds: Speeds) -> BuildSpeed:
        return cls(
            variant=variant, decode_tps=speeds.long_decode_tps, prefill_tps=speeds.prefill_tps,
            step_seconds=step_seconds(speeds),
        )  # fmt: skip


class CudaOffer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    download_bytes: int
    current: BuildSpeed | None = None  # the running build, measured on the main model (if it was)


class BuildTrial(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tried: Variant
    tag: str
    kept: bool  # the tried build runs from now on
    speeds: tuple[BuildSpeed, ...] = ()  # each build measured, on the same model
    missing: tuple[str, ...] = ()  # libraries the tried build could not load (it saw no GPU)
    model_id: str | None = None
    at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def can_try_cuda(hardware: HardwareProfile, engine: EngineInstall | None, libraries: frozenset[str]) -> bool:
    """An NVIDIA GPU with its driver runs on another build because the CUDA runtime is
    not installed (with it, the CUDA build is installed from the start)."""
    if engine is None or engine.variant not in (Variant.VULKAN, Variant.CPU) or cuda_runtimes(libraries):
        return False
    return any(Backend.CUDA in g.backends and g.usable and not g.integrated for g in hardware.gpus)


def current_speed(calibration: Calibration | None, variant: Variant, model_id: str | None) -> BuildSpeed | None:
    """The running build's measured speed on this model (the latest GPU measurement)."""
    if calibration is None or model_id is None:
        return None
    found = [r for r in calibration.counted() if r.model_id == model_id and r.gpu_layers > 0]
    if not found:
        return None
    r = found[-1]
    speeds = Speeds(
        short_context=r.short_context, short_decode_tps=r.short_decode_tps, long_context=r.long_context,
        long_decode_tps=r.long_decode_tps, prompt_tokens=r.prompt_tokens, prefill_tps=r.prefill_tps,
    )  # fmt: skip
    return BuildSpeed.of(variant, speeds)


def fastest(speeds: tuple[BuildSpeed, ...]) -> BuildSpeed:
    return min(speeds, key=lambda s: s.step_seconds)


class TrialStore:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or engines_dir() / "trial.json"

    def load(self) -> BuildTrial | None:
        try:
            return BuildTrial.model_validate_json(self.path.read_text())
        except (OSError, ValueError):
            return None

    def save(self, trial: BuildTrial) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(trial.model_dump_json(indent=2))
