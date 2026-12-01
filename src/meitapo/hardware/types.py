"""Hardware profile data model.

A `HardwareProfile` is a plain, serialisable snapshot of a machine. Probes
produce it, the planner consumes it, and tests load fake ones from JSON
fixtures — so nothing in this module may touch the real system.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

MiB = 1024**2
GiB = 1024**3


class Backend(StrEnum):
    """Compute backends an inference engine can use on a device."""

    CUDA = "cuda"
    ROCM = "rocm"
    METAL = "metal"
    VULKAN = "vulkan"


class GpuVendor(StrEnum):
    NVIDIA = "nvidia"
    AMD = "amd"
    INTEL = "intel"
    APPLE = "apple"
    OTHER = "other"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Note(_Frozen):
    """A diagnostic or explanation shown to the user.

    `code` is stable (the UI translates by it); `message` is the English fallback.
    """

    code: str
    message: str


class CpuInfo(_Frozen):
    name: str
    arch: str  # normalised: "x86_64", "arm64", or the raw machine string
    physical_cores: int
    logical_cores: int
    features: tuple[str, ...] = ()  # sorted, normalised, e.g. ("avx2", "fma")


class MemoryInfo(_Frozen):
    total_bytes: int
    available_bytes: int


class GpuInfo(_Frozen):
    vendor: GpuVendor
    name: str
    integrated: bool
    vram_bytes: int | None = None  # None when the driver does not report it
    vram_free_bytes: int | None = None
    driver: str | None = None
    pci_slot: str | None = None  # "0000:01:00.0"; used to merge probe results
    backends: tuple[Backend, ...] = ()  # empty = not usable for inference
    compute_capability: float | None = None  # NVIDIA only, e.g. 8.6
    spec_bandwidth_gbs: float | None = None  # from a spec table, when known
    notes: tuple[Note, ...] = ()

    @property
    def usable(self) -> bool:
        return bool(self.backends)


class HardwareProfile(_Frozen):
    os: str  # "linux", "darwin", "windows"
    cpu: CpuInfo
    memory: MemoryInfo
    gpus: tuple[GpuInfo, ...] = ()
    unified_memory: bool = False  # CPU and GPU share one memory pool (Apple Silicon)
    disk_free_bytes: int | None = None  # free space where models are stored
    notes: tuple[Note, ...] = ()
