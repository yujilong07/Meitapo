"""Hardware detection: what this machine can run."""

from meitapo.hardware.detect import detect
from meitapo.hardware.types import (
    Backend,
    CpuInfo,
    GpuInfo,
    GpuVendor,
    HardwareProfile,
    MemoryInfo,
    Note,
)

__all__ = [
    "Backend",
    "CpuInfo",
    "GpuInfo",
    "GpuVendor",
    "HardwareProfile",
    "MemoryInfo",
    "Note",
    "detect",
]
