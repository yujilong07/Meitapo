"""Low-level system probes.

Each probe is split in two: a runner that touches the OS (reads a file, runs
a command) and a pure parser that turns text into data. Parsers are unit
tested with captured output; runners stay trivial. Probes never raise — a
failed probe means "unknown", not a crash.
"""

from __future__ import annotations

import csv
import re
import shlex
import shutil
import subprocess
from pathlib import Path

from meitapo.hardware.types import Backend, GiB, GpuInfo, GpuVendor, MiB, Note

# --------------------------------------------------------------------------
# Runners


def run(cmd: list[str], timeout: float = 5.0) -> str | None:
    """Run a command; return its stdout, or None if missing, failing or slow."""
    if shutil.which(cmd[0]) is None:
        return None
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout if result.returncode == 0 else None


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(errors="replace")
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    text = read_text(path)
    try:
        return int(text.strip()) if text else None
    except ValueError:
        return None


# --------------------------------------------------------------------------
# CPU

# Instruction-set features inference engines pick kernels by (llama.cpp is
# far slower on x86 without AVX2). Maps raw OS flag names to our names.
_X86_FLAGS = {
    "avx": "avx",
    "avx1.0": "avx",  # macOS spelling
    "avx2": "avx2",
    "fma": "fma",
    "f16c": "f16c",
    "avx512f": "avx512f",
    "avx512_vnni": "avx512_vnni",
    "avx512vnni": "avx512_vnni",  # macOS spelling
    "avx512_bf16": "avx512_bf16",
    "avx_vnni": "avx_vnni",
    "amx_tile": "amx",
}
_ARM_FLAGS = {
    "asimd": "neon",
    "asimddp": "dotprod",
    "i8mm": "i8mm",
    "sve": "sve",
    "sve2": "sve2",
    "bf16": "bf16",
}


def normalise_cpu_flags(raw_flags: str) -> tuple[str, ...]:
    found = set()
    for flag in raw_flags.lower().split():
        mapped = _X86_FLAGS.get(flag) or _ARM_FLAGS.get(flag)
        if mapped:
            found.add(mapped)
    return tuple(sorted(found))


def parse_proc_cpuinfo(text: str) -> tuple[str | None, tuple[str, ...]]:
    """Return (CPU name, normalised features) from Linux /proc/cpuinfo."""
    first: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            first.setdefault(key.strip().lower(), value.strip())
    name = first.get("model name") or first.get("hardware")
    # On x86 "model" is a number; on ARM boards it is a readable name.
    if not name and first.get("model") and not first["model"].isdigit():
        name = first["model"]
    flags = first.get("flags") or first.get("features") or ""
    return name, normalise_cpu_flags(flags)


def normalise_arch(machine: str) -> str:
    m = machine.lower()
    if m in ("x86_64", "amd64"):
        return "x86_64"
    if m in ("arm64", "aarch64"):
        return "arm64"
    return m


# --------------------------------------------------------------------------
# GPU: NVIDIA via nvidia-smi (Linux and Windows)

_NVIDIA_FIELDS = "pci.bus_id,name,memory.total,memory.free,driver_version"
NVIDIA_SMI_QUERY = ["nvidia-smi", f"--query-gpu={_NVIDIA_FIELDS},compute_cap", "--format=csv,noheader,nounits"]
# Drivers older than ~510 do not know compute_cap.
NVIDIA_SMI_QUERY_LEGACY = ["nvidia-smi", f"--query-gpu={_NVIDIA_FIELDS}", "--format=csv,noheader,nounits"]


def _mib(value: str) -> int | None:
    try:
        return int(float(value)) * MiB
    except ValueError:  # "[N/A]" and friends
        return None


def _float(value: str) -> float | None:
    try:
        return float(value.strip())
    except ValueError:
        return None


def normalise_pci_slot(bus_id: str) -> str:
    """nvidia-smi prints '00000000:01:00.0'; sysfs uses '0000:01:00.0'."""
    return bus_id.strip().lower()[-12:]


def parse_nvidia_smi(text: str) -> list[GpuInfo]:
    gpus = []
    for row in csv.reader(text.splitlines()):
        if len(row) < 5:
            continue
        bus_id, name, total, free, driver = (cell.strip() for cell in row[:5])
        compute_capability = _float(row[5]) if len(row) > 5 else None
        gpus.append(
            GpuInfo(
                vendor=GpuVendor.NVIDIA,
                name=name,
                integrated=False,
                vram_bytes=_mib(total),
                vram_free_bytes=_mib(free),
                driver=f"nvidia {driver}",
                pci_slot=normalise_pci_slot(bus_id),
                backends=(Backend.CUDA, Backend.VULKAN),
                compute_capability=compute_capability,
            )
        )
    return gpus


# --------------------------------------------------------------------------
# GPU: Linux PCI scan via sysfs (every vendor; the only source for AMD/Intel)

_PCI_VENDORS = {"0x10de": GpuVendor.NVIDIA, "0x1002": GpuVendor.AMD, "0x8086": GpuVendor.INTEL}
_VENDOR_LABELS = {GpuVendor.NVIDIA: "NVIDIA", GpuVendor.AMD: "AMD", GpuVendor.INTEL: "Intel"}


def parse_lspci_mm(text: str) -> dict[str, str]:
    """Map PCI slot -> readable GPU name from `lspci -D -mm` output."""
    names = {}
    for line in text.splitlines():
        try:
            fields = shlex.split(line)
        except ValueError:
            continue
        if len(fields) < 4:
            continue
        slot, _cls, _vendor, device = fields[:4]
        # "GP108M [GeForce MX150]" -> "GeForce MX150"
        bracket = re.search(r"\[([^\]]+)\]\s*$", device)
        names[slot.lower()] = bracket.group(1) if bracket else device
    return names


def _classify_linux_gpu(
    vendor: GpuVendor, driver: str | None, slot: str, vram: int | None, dev_root: Path
) -> tuple[bool, tuple[Backend, ...], tuple[Note, ...]]:
    """Return (integrated, usable backends, diagnostics) for one PCI GPU."""
    if vendor is GpuVendor.NVIDIA:
        if driver == "nvidia":
            return False, (Backend.CUDA, Backend.VULKAN), ()
        if driver == "nouveau":
            return False, (), (
                Note(
                    code="gpu.nvidia.nouveau",
                    message=(
                        "This NVIDIA GPU runs on the open-source 'nouveau' driver: no CUDA, "
                        "and older GPUs stay at low clocks. Install NVIDIA's proprietary "
                        "driver to use it for inference."
                    ),
                ),
            )
        return False, (), (
            Note(code="gpu.nvidia.no_driver", message="No NVIDIA driver is bound to this GPU."),
        )
    if vendor is GpuVendor.AMD:
        if driver != "amdgpu":
            return False, (), (
                Note(code="gpu.amd.no_amdgpu", message="AMD GPU without the 'amdgpu' driver is not usable."),
            )
        # APUs expose only a small carve-out as "VRAM".
        integrated = vram is not None and vram < 2 * GiB
        backends = [Backend.VULKAN]
        if (dev_root / "kfd").exists():
            backends.insert(0, Backend.ROCM)
        return integrated, tuple(backends), ()
    if vendor is GpuVendor.INTEL:
        # Intel integrated graphics always sits at PCI 00:02.0.
        integrated = slot.endswith("00:02.0")
        backends = (Backend.VULKAN,) if driver in ("i915", "xe") else ()
        return integrated, backends, ()
    return True, (), ()


def scan_linux_pci_gpus(
    sys_root: Path = Path("/sys"),
    dev_root: Path = Path("/dev"),
    names: dict[str, str] | None = None,
) -> list[GpuInfo]:
    """List display controllers from sysfs. Roots are parameters so tests can fake them."""
    devices = sys_root / "bus" / "pci" / "devices"
    if not devices.is_dir():
        return []
    gpus = []
    for dev in sorted(devices.iterdir()):
        pci_class = (read_text(dev / "class") or "").strip()
        if not pci_class.startswith("0x03"):  # 0x03xxxx = display controller
            continue
        vendor_id = (read_text(dev / "vendor") or "").strip().lower()
        device_id = (read_text(dev / "device") or "").strip().lower()
        vendor = _PCI_VENDORS.get(vendor_id, GpuVendor.OTHER)
        driver_link = dev / "driver"
        driver = driver_link.resolve().name if driver_link.exists() else None
        slot = dev.name.lower()
        vram = _read_int(dev / "mem_info_vram_total")
        used = _read_int(dev / "mem_info_vram_used")
        integrated, backends, notes = _classify_linux_gpu(vendor, driver, slot, vram, dev_root)
        label = _VENDOR_LABELS.get(vendor, "Unknown")
        name = (names or {}).get(slot) or f"GPU [{vendor_id[2:]}:{device_id[2:]}]"
        gpus.append(
            GpuInfo(
                vendor=vendor,
                name=f"{label} {name}",
                integrated=integrated,
                vram_bytes=vram,
                vram_free_bytes=vram - used if vram is not None and used is not None else None,
                driver=driver,
                pci_slot=slot,
                backends=backends,
                notes=notes,
            )
        )
    return gpus


def merge_gpus(sysfs: list[GpuInfo], smi: list[GpuInfo]) -> list[GpuInfo]:
    """Prefer nvidia-smi's richer data for GPUs both sources report."""
    by_slot = {g.pci_slot: g for g in smi}
    merged = [by_slot.pop(g.pci_slot, g) for g in sysfs]
    return merged + list(by_slot.values())


# --------------------------------------------------------------------------
# Apple Silicon

# Unified-memory bandwidth in GB/s from Apple's specs. Where a tier has
# several bin options, the lower one is used (conservative).
_APPLE_BANDWIDTH = {
    ("M1", ""): 68, ("M1", "Pro"): 200, ("M1", "Max"): 400, ("M1", "Ultra"): 800,
    ("M2", ""): 100, ("M2", "Pro"): 200, ("M2", "Max"): 400, ("M2", "Ultra"): 800,
    ("M3", ""): 100, ("M3", "Pro"): 150, ("M3", "Max"): 300, ("M3", "Ultra"): 819,
    ("M4", ""): 120, ("M4", "Pro"): 273, ("M4", "Max"): 410,
    ("M5", ""): 153,
}  # fmt: skip
_APPLE_TIER_DEFAULT = {"": 100, "Pro": 200, "Max": 400, "Ultra": 800}


def apple_chip_bandwidth_gbs(chip: str) -> float | None:
    match = re.search(r"Apple (M\d+)(?: (Pro|Max|Ultra))?", chip)
    if not match:
        return None
    generation, tier = match.group(1), match.group(2) or ""
    return float(_APPLE_BANDWIDTH.get((generation, tier), _APPLE_TIER_DEFAULT[tier]))


def apple_gpu_working_set_bytes(total_ram: int) -> int:
    """macOS lets the GPU wire roughly 2/3 of RAM on small machines, 3/4 on large ones."""
    share = 0.75 if total_ram > 36 * GiB else 0.67
    return int(total_ram * share)
