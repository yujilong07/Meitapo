"""Which GPUs an installed llama.cpp build can really use.

The hardware probe sees a GPU and its driver; that does not mean a build can use it.
A CUDA build on Linux needs the CUDA runtime libraries; without them llama.cpp lists
no devices and silently runs everything on the CPU (and puts what was meant for VRAM
in RAM). So the build is asked (`llama-server --list-devices`), and the planner only
places layers on GPUs the build confirmed.

Runners touch the OS and never raise; parsers and planning helpers are pure.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from meitapo.hardware.types import Backend, GpuInfo, HardwareProfile, MiB, Note

LIST_TIMEOUT = 60  # seconds; loading the backends can take a while on first use

# Device names are the backend's name and an index: CUDA0, ROCm1, Vulkan0, MTL0.
_DEVICE_RE = re.compile(
    r"^\s*(?P<name>[A-Za-z]+\d+):\s*(?P<desc>.*?)\s*(?:\((?P<total>\d+) MiB, (?P<free>\d+) MiB free\))?\s*$"
)
_BACKENDS = {"cuda": Backend.CUDA, "rocm": Backend.ROCM, "hip": Backend.ROCM, "vulkan": Backend.VULKAN,
             "mtl": Backend.METAL, "metal": Backend.METAL}  # fmt: skip
# The library each backend loads, to name what it misses when it lists nothing.
_BACKEND_LIBS = {Backend.CUDA: "libggml-cuda.so", Backend.ROCM: "libggml-hip.so", Backend.VULKAN: "libggml-vulkan.so"}


class EngineDevice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str  # what llama-server's --device takes, e.g. "Vulkan1"
    backend: Backend | None  # None: a backend Meitapo does not plan for
    description: str  # e.g. "NVIDIA GeForce RTX 4060 Laptop GPU"
    total_bytes: int | None = None
    free_bytes: int | None = None


# --------------------------------------------------------------------------
# Asking the build


def parse_devices(text: str) -> tuple[EngineDevice, ...]:
    """`llama-server --list-devices` output -> devices ("(none)" -> none)."""
    devices = []
    listing = False
    for line in text.splitlines():
        if line.strip().lower().startswith("available devices"):
            listing = True
            continue
        match = _DEVICE_RE.match(line) if listing else None
        if match is None:
            continue
        prefix = re.match(r"[A-Za-z]+", match["name"]).group(0).lower()  # type: ignore[union-attr]
        devices.append(
            EngineDevice(
                name=match["name"],
                backend=_BACKENDS.get(prefix),
                description=match["desc"],
                total_bytes=int(match["total"]) * MiB if match["total"] else None,
                free_bytes=int(match["free"]) * MiB if match["free"] else None,
            )
        )
    return tuple(devices)


def list_devices(server: Path) -> tuple[EngineDevice, ...] | None:
    """The devices this build can use; None if it could not even be asked."""
    try:
        done = subprocess.run(
            [str(server), "--list-devices"], capture_output=True, text=True, timeout=LIST_TIMEOUT, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_devices(done.stdout + "\n" + done.stderr)


def missing_libraries(root: Path, backend: Backend) -> tuple[str, ...]:
    """Shared libraries a backend's module cannot find (Linux, via ldd), e.g.
    ("libcudart.so.13", "libcublas.so.13"). Empty when unknown or nothing is missing."""
    library = _BACKEND_LIBS.get(backend)
    if library is None or not (root / library).exists():
        return ()
    try:
        done = subprocess.run(["ldd", str(root / library)], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return ()
    return parse_missing(done.stdout)


def parse_missing(ldd_output: str) -> tuple[str, ...]:
    return tuple(
        line.split("=>")[0].strip() for line in ldd_output.splitlines() if "=>" in line and "not found" in line
    )


# --------------------------------------------------------------------------
# Planning with what the build confirmed (pure)


def confirmed_profile(profile: HardwareProfile, devices: Sequence[EngineDevice] | None) -> HardwareProfile:
    """The profile with each GPU keeping only the backends the build showed it with.
    None (the build was never asked, e.g. a llama-server on PATH) changes nothing."""
    if devices is None:
        return profile
    gpus = []
    for gpu in profile.gpus:
        seen = tuple(b for b in gpu.backends if any(d.backend == b and matches(gpu, d) for d in devices))
        gpus.append(gpu if seen == gpu.backends else gpu.model_copy(update={"backends": seen}))
    return profile.model_copy(update={"gpus": tuple(gpus)})


def matches(gpu: GpuInfo, device: EngineDevice) -> bool:
    """Whether a build's device is this GPU. Names differ between the driver and the
    backend ("Intel UHD Graphics" / "Intel(R) Graphics (ADL GT2)"), so: every model
    number in the GPU's name (4060, 7900, M3) appears in the device's; for names with
    none, the vendor and the memory size (within 10%) agree."""
    gpu_words, device_words = _words(gpu.name), _words(device.description)
    numbered = [w for w in gpu_words if any(c.isdigit() for c in w)]
    if numbered:
        return all(w in device_words for w in numbered)
    if gpu.vendor.value not in device_words and gpu.vendor.value not in device.description.lower():
        return False
    if gpu.vram_bytes and device.total_bytes:
        return abs(gpu.vram_bytes - device.total_bytes) <= gpu.vram_bytes * 0.1
    return True


def device_args(
    profile: HardwareProfile, devices: Sequence[EngineDevice] | None, backend: Backend | None, on_gpu: bool
) -> list[str]:
    """`--device` for llama-server: the planned GPUs only. Without it llama.cpp also
    spreads layers over integrated GPUs, whose memory is the RAM the plan left free.
    A CPU placement uses no device at all."""
    if devices is None:
        return []  # unknown build: leave it to llama.cpp
    if not on_gpu or backend is None:
        return ["--device", "none"]
    planned = [g for g in profile.gpus if backend in g.backends and (not g.integrated or profile.unified_memory)]
    names = [d.name for d in devices if d.backend == backend and any(matches(g, d) for g in planned)]
    return ["--device", ",".join(names)] if names else []


def no_gpu_note(variant: str, backend: Backend, missing: Sequence[str]) -> Note:
    why = f": it cannot load {', '.join(missing)}" if missing else ""
    return Note(
        code="engine.build_sees_no_gpu",
        message=f"The {variant} build of llama.cpp sees no GPU here{why}.",
    )


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", re.sub(r"\((r|tm)\)", " ", text.lower())))
