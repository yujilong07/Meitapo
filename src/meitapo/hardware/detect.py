"""Assemble a HardwareProfile for the machine we are running on."""

from __future__ import annotations

import os
import platform
import shutil
import sys
from pathlib import Path

import psutil

from meitapo.hardware.probes import (
    NVIDIA_SMI_QUERY,
    NVIDIA_SMI_QUERY_LEGACY,
    apple_chip_bandwidth_gbs,
    apple_gpu_working_set_bytes,
    merge_gpus,
    normalise_arch,
    normalise_cpu_flags,
    parse_lspci_mm,
    parse_nvidia_smi,
    parse_proc_cpuinfo,
    read_text,
    run,
    scan_linux_pci_gpus,
)
from meitapo.hardware.types import (
    Backend,
    CpuInfo,
    GpuInfo,
    GpuVendor,
    HardwareProfile,
    MemoryInfo,
    Note,
)
from meitapo.paths import models_dir, nearest_existing


def detect(models_path: Path | None = None) -> HardwareProfile:
    """Probe the current machine. Never raises: failed probes become notes."""
    notes: list[Note] = []
    os_name = _os_name()
    cpu = _detect_cpu(os_name)
    vm = psutil.virtual_memory()
    memory = MemoryInfo(total_bytes=vm.total, available_bytes=vm.available)
    try:
        gpus, unified = _detect_gpus(os_name, cpu, memory, notes)
    except Exception as exc:  # a broken probe must not stop the app
        gpus, unified = [], False
        notes.append(Note(code="probe.gpu_failed", message=f"GPU detection failed: {exc!r}"))
    notes.extend(_environment_notes())
    return HardwareProfile(
        os=os_name,
        cpu=cpu,
        memory=memory,
        gpus=tuple(gpus),
        unified_memory=unified,
        disk_free_bytes=_disk_free(models_path or models_dir()),
        notes=tuple(notes),
    )


def _os_name() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform == "win32":
        return "windows"
    return platform.system().lower() or sys.platform


def _detect_cpu(os_name: str) -> CpuInfo:
    arch = normalise_arch(platform.machine())
    logical = psutil.cpu_count(logical=True) or os.cpu_count() or 1
    physical = psutil.cpu_count(logical=False) or logical
    name: str | None = None
    features: tuple[str, ...] = ()
    if os_name == "linux":
        text = read_text(Path("/proc/cpuinfo"))
        if text:
            name, features = parse_proc_cpuinfo(text)
    elif os_name == "darwin":
        name = (run(["sysctl", "-n", "machdep.cpu.brand_string"]) or "").strip() or None
        if arch == "arm64":
            features = ("dotprod", "neon")  # every Apple Silicon chip has both
        else:
            raw = " ".join(
                filter(None, [run(["sysctl", "-n", key]) for key in ("machdep.cpu.features", "machdep.cpu.leaf7_features")])
            )
            features = normalise_cpu_flags(raw)
    elif os_name == "windows":
        name, features = _windows_cpu()
    return CpuInfo(
        name=name or platform.processor() or "Unknown CPU",
        arch=arch,
        physical_cores=physical,
        logical_cores=logical,
        features=features,
    )


def _windows_cpu() -> tuple[str | None, tuple[str, ...]]:
    name = None
    if sys.platform == "win32":
        import winreg

        key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                name = str(winreg.QueryValueEx(key, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    features = []
    try:
        import ctypes

        is_present = ctypes.windll.kernel32.IsProcessorFeaturePresent  # type: ignore[attr-defined]
        # PF_AVX_INSTRUCTIONS_AVAILABLE = 39, PF_AVX2_... = 40, PF_AVX512F_... = 41
        for code, feature in ((39, "avx"), (40, "avx2"), (41, "avx512f")):
            if is_present(code):
                features.append(feature)
    except (AttributeError, OSError):
        pass
    return name, tuple(sorted(features))


def _detect_gpus(
    os_name: str, cpu: CpuInfo, memory: MemoryInfo, notes: list[Note]
) -> tuple[list[GpuInfo], bool]:
    """Return (GPUs, whether memory is unified)."""
    if os_name == "darwin" and cpu.arch == "arm64":
        apple_gpu = GpuInfo(
            vendor=GpuVendor.APPLE,
            name=f"{cpu.name} GPU",
            integrated=True,
            vram_bytes=apple_gpu_working_set_bytes(memory.total_bytes),
            driver="metal",
            backends=(Backend.METAL,),
            spec_bandwidth_gbs=apple_chip_bandwidth_gbs(cpu.name),
        )
        return [apple_gpu], True

    smi_output = run(NVIDIA_SMI_QUERY) or run(NVIDIA_SMI_QUERY_LEGACY)
    smi = parse_nvidia_smi(smi_output) if smi_output else []
    if os_name == "linux":
        lspci_output = run(["lspci", "-D", "-mm"])
        names = parse_lspci_mm(lspci_output) if lspci_output else {}
        return merge_gpus(scan_linux_pci_gpus(names=names), smi), False
    if os_name in ("windows", "darwin"):
        notes.append(
            Note(
                code="gpu.partial_detection",
                message="On this OS only NVIDIA GPUs (via nvidia-smi) are detected so far.",
            )
        )
    return smi, False


def _environment_notes() -> list[Note]:
    if Path("/.flatpak-info").exists():
        return [
            Note(
                code="env.flatpak",
                message=(
                    "Running inside a Flatpak sandbox: GPU tools and drivers may be hidden. "
                    "Run Meitapo outside the sandbox for complete detection."
                ),
            )
        ]
    if Path("/.dockerenv").exists() or Path("/run/.containerenv").exists():
        return [
            Note(
                code="env.container",
                message="Running inside a container: only GPUs passed through to it are visible.",
            )
        ]
    return []


def _disk_free(path: Path) -> int | None:
    try:
        return shutil.disk_usage(nearest_existing(path)).free
    except OSError:
        return None
