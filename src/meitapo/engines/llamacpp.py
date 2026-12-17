"""Install prebuilt llama.cpp from GitHub releases, and find what is installed.

llama.cpp publishes a build for every commit as a release tagged `bNNNNN`
(marked prerelease), with archives per OS, CPU architecture and backend:
    llama-b12902-bin-ubuntu-x64.tar.gz            CPU, Linux x86-64
    llama-b12902-bin-ubuntu-vulkan-x64.tar.gz     Vulkan
    llama-b12902-bin-ubuntu-cuda-13.5-x64.tar.gz  CUDA 13 (Turing and newer)
    llama-b12902-bin-macos-arm64.tar.gz           Apple Silicon (Metal)
    llama-b12902-bin-win-cpu-x64.zip              Windows
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import tarfile
import zipfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.download import ProgressFn, RemoteFile, download_file
from meitapo.engines.devices import EngineDevice, list_devices, missing_libraries, no_gpu_note
from meitapo.files import write_whole
from meitapo.hardware.types import Backend, HardwareProfile, Note
from meitapo.paths import data_dir

RELEASES_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases"
BUILD_TAG_RE = re.compile(r"^b\d+$")
RELEASE_PAGES = 3  # builds land many times a day; the newest match is near the top
# CUDA 13 dropped GPUs older than Turing (compute capability 7.5).
CUDA13_MIN_COMPUTE_CAPABILITY = 7.5


class Variant(StrEnum):
    CPU = "cpu"
    VULKAN = "vulkan"
    CUDA = "cuda"
    ROCM = "rocm"
    METAL = "metal"
    SYSTEM = "system"  # a llama-server found on PATH; its backend is unknown


class EngineError(RuntimeError):
    pass


class EngineInstall(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tag: str
    variant: Variant
    root: Path  # directory holding llama-server and its libraries
    server: Path
    # What the build itself says it can use (`--list-devices`); None: not asked yet.
    devices: tuple[EngineDevice, ...] | None = None
    notes: tuple[Note, ...] = ()  # why this build (e.g. the CUDA one could not see the GPU)

    @property
    def backend(self) -> Backend | None:
        return VARIANT_BACKEND.get(self.variant)

    @property
    def sees_its_gpu(self) -> bool:
        """A GPU build that lists no GPU of its kind runs everything on the CPU."""
        if self.backend is None or self.devices is None:
            return True  # a CPU build, or one never asked
        return any(d.backend == self.backend for d in self.devices)


VARIANT_BACKEND = {
    Variant.CUDA: Backend.CUDA, Variant.ROCM: Backend.ROCM, Variant.VULKAN: Backend.VULKAN, Variant.METAL: Backend.METAL,
}  # fmt: skip


def engines_dir() -> Path:
    return data_dir() / "engines" / "llama.cpp"


# --------------------------------------------------------------------------
# Choosing a build


def choose_variant(profile: HardwareProfile, libraries: frozenset[str] = frozenset()) -> Variant:
    """The build for the best accelerator, using what is already set up here.

    A vendor build (CUDA, ROCm) needs the vendor's runtime libraries; Linux archives do
    not bring them (Windows CUDA builds do: `cudart_asset`). So it is chosen only when
    they come with it or `libraries` (`system_libraries`) has them, e.g. the CUDA
    toolkit is installed. Otherwise Vulkan, which needs only the
    GPU driver: a small download that works now. Whether a vendor build would be
    faster is measured before offering its runtime (hundreds of MB)."""
    if profile.unified_memory and any(Backend.METAL in g.backends for g in profile.gpus):
        return Variant.METAL
    discrete = [g for g in profile.gpus if g.usable and not g.integrated]
    cuda_ready = profile.os == "windows" or bool(cuda_runtimes(libraries))  # Windows: runtime downloaded with it
    if any(Backend.CUDA in g.backends for g in discrete) and cuda_ready:
        return Variant.CUDA
    if any(Backend.ROCM in g.backends for g in discrete) and rocm_runtime(libraries):
        return Variant.ROCM
    if any(Backend.VULKAN in g.backends for g in discrete):
        return Variant.VULKAN
    for backend, variant in ((Backend.CUDA, Variant.CUDA), (Backend.ROCM, Variant.ROCM)):
        if any(backend in g.backends for g in discrete):
            return variant  # no Vulkan to fall back on: try it (a note says what it misses)
    return Variant.CPU


# -- what is already installed --------------------------------------------------------

_CUDA_LINUX = re.compile(r"^lib(cudart|cublas)\.so\.(\d+)$")
_CUDA_WINDOWS = re.compile(r"^(cudart|cublas)64_(\d+)\.dll$")


def system_libraries(os_name: str) -> frozenset[str]:
    """Shared library file names the system can load (lower case): Linux's loader cache
    and LD_LIBRARY_PATH, Windows' PATH. Never raises; empty when unknown."""
    names: set[str] = set()
    try:
        if os_name == "linux":
            done = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True, timeout=30, check=False)
            names |= parse_ldconfig(done.stdout)
            folders = os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep)
        elif os_name == "windows":
            folders = os.environ.get("PATH", "").split(os.pathsep)
        else:
            return frozenset()
        for folder in filter(None, folders):
            path = Path(folder)
            if path.is_dir():
                names |= {f.name.lower() for f in path.iterdir()}
    except (OSError, subprocess.SubprocessError):
        pass
    return frozenset(names)


def parse_ldconfig(text: str) -> frozenset[str]:
    """`ldconfig -p` lines ("\tlibcudart.so.13 (libc6,x86-64) => /usr/...") -> names."""
    return frozenset(line.split()[0].lower() for line in text.splitlines()[1:] if "=>" in line)


def cuda_runtimes(libraries: frozenset[str]) -> frozenset[int]:
    """CUDA major versions whose runtime and cuBLAS are both installed."""
    found: dict[str, set[int]] = {"cudart": set(), "cublas": set()}
    for name in libraries:
        match = _CUDA_LINUX.match(name) or _CUDA_WINDOWS.match(name)
        if match:
            found[match.group(1)].add(int(match.group(2)))
    return frozenset(found["cudart"] & found["cublas"])


def rocm_runtime(libraries: frozenset[str]) -> bool:
    return any(n.startswith(("libamdhip64.so", "amdhip64")) for n in libraries)


def fallbacks(profile: HardwareProfile, first: Variant) -> list[Variant]:
    """Builds to try in order when one cannot see the GPU: a vendor build first, then
    Vulkan (works through the GPU driver alone, no toolkit), then the CPU."""
    chain = [first]
    discrete = [g for g in profile.gpus if not g.integrated or profile.unified_memory]
    if first in (Variant.CUDA, Variant.ROCM) and any(Backend.VULKAN in g.backends for g in discrete):
        chain.append(Variant.VULKAN)
    if first is not Variant.CPU:
        chain.append(Variant.CPU)
    return chain


def _asset_regex(os_name: str, arch: str, variant: Variant) -> re.Pattern[str]:
    a = {"x86_64": "x64", "arm64": "arm64"}.get(arch)
    if a is None:
        raise EngineError(f"no prebuilt llama.cpp for CPU architecture {arch!r}; build it from source")
    if os_name == "darwin":
        return re.compile(rf"^llama-b\d+-bin-macos-{a}\.tar\.gz$")
    if os_name == "linux":
        prefix, ext = "ubuntu", r"\.tar\.gz"
        kinds = {
            Variant.CPU: "", Variant.VULKAN: "vulkan-", Variant.CUDA: r"cuda-(?P<ver>[\d.]+)-",
            Variant.ROCM: r"rocm-[\d.]+-",
        }  # fmt: skip
    elif os_name == "windows":
        prefix, ext = "win", r"\.zip"
        kinds = {
            Variant.CPU: "cpu-", Variant.VULKAN: "vulkan-", Variant.CUDA: r"cuda-(?P<ver>[\d.]+)-",
            Variant.ROCM: r"rocm-[\d.]+-",
        }  # fmt: skip
    else:
        raise EngineError(f"no prebuilt llama.cpp for {os_name!r}")
    if variant not in kinds:
        raise EngineError(f"no {variant} build of llama.cpp for {os_name}")
    return re.compile(rf"^llama-b\d+-bin-{prefix}-{kinds[variant]}{a}{ext}$")


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(p) for p in text.split("."))


def select_asset(
    asset_names: list[str],
    os_name: str,
    arch: str,
    variant: Variant,
    min_compute_capability: float | None = None,
    cuda_majors: frozenset[int] = frozenset(),
) -> str | None:
    """Pick the archive for this machine from one release's asset names. `cuda_majors`:
    the CUDA runtimes installed here; a CUDA build for one of them is preferred."""
    pattern = _asset_regex(os_name, arch, variant)
    matches = [(name, m) for name in asset_names if (m := pattern.match(name))]
    if variant is not Variant.CUDA or not matches:
        return matches[0][0] if matches else None
    # Newest CUDA the GPUs support.
    old_gpu = min_compute_capability is not None and min_compute_capability < CUDA13_MIN_COMPUTE_CAPABILITY
    usable = [(name, _version(m.group("ver"))) for name, m in matches]
    if old_gpu:
        usable = [(name, v) for name, v in usable if v < (13,)]
    installed = [(name, v) for name, v in usable if v[0] in cuda_majors]
    usable = installed or usable
    return max(usable, key=lambda item: item[1])[0] if usable else None


def cudart_asset(asset_names: list[str], cuda_asset: str) -> str | None:
    """The CUDA runtime archive published next to a CUDA build (NVIDIA's redistributable
    libcudart and cuBLAS), for that CUDA version; None if there is none."""
    if match := re.search(r"-win-cuda-([\d.]+)-(\w+)\.zip$", cuda_asset):
        wanted = f"cudart-llama-bin-win-cuda-{match.group(1)}-{match.group(2)}.zip"
    elif match := re.match(r"^llama-(b\d+)-bin-ubuntu-cuda-([\d.]+)-(\w+)\.tar\.gz$", cuda_asset):
        wanted = f"cudart-llama-{match.group(1)}-bin-ubuntu-cuda-{match.group(2)}-{match.group(3)}.tar.gz"
    else:
        return None
    return wanted if wanted in asset_names else None


@dataclass(frozen=True)
class Build:
    tag: str
    assets: tuple[RemoteFile, ...]  # the archive, plus the CUDA runtime on Windows (or when asked)
    urls: tuple[str, ...]

    @property
    def size(self) -> int:
        return sum(a.size for a in self.assets)


def find_build(
    client: httpx.Client,
    profile: HardwareProfile,
    variant: Variant,
    cuda_majors: frozenset[int] = frozenset(),
    with_runtime: bool = False,
) -> Build:
    """Newest build release that has an archive for this machine and variant. CUDA
    builds come with their runtime on Windows always, elsewhere when `with_runtime`."""
    cuda_gpus = [g.compute_capability for g in profile.gpus if Backend.CUDA in g.backends and g.compute_capability]
    min_cc = min(cuda_gpus) if cuda_gpus else None
    for page in range(1, RELEASE_PAGES + 1):
        response = client.get(RELEASES_API, params={"per_page": 30, "page": page})
        response.raise_for_status()
        for release in response.json():
            if not BUILD_TAG_RE.match(release.get("tag_name", "")):
                continue
            by_name = {a["name"]: a for a in release.get("assets", [])}
            chosen = select_asset(list(by_name), profile.os, profile.cpu.arch, variant, min_cc, cuda_majors)
            if chosen is None:
                continue
            names = [chosen]
            runtime = cudart_asset(list(by_name), chosen) if variant is Variant.CUDA else None
            if with_runtime and runtime is None:
                continue  # this release has no runtime for its CUDA build
            if runtime and (with_runtime or profile.os == "windows"):
                names.append(runtime)
            assets = tuple(
                RemoteFile(path=n, size=by_name[n]["size"], sha256=_sha256(by_name[n].get("digest"))) for n in names
            )
            return Build(release["tag_name"], assets, tuple(by_name[n]["browser_download_url"] for n in names))
    raise EngineError(f"no llama.cpp {variant} build found for {profile.os}/{profile.cpu.arch}")


def _sha256(digest: str | None) -> str | None:
    return digest.removeprefix("sha256:") if digest and digest.startswith("sha256:") else None


# --------------------------------------------------------------------------
# Installing


def install(
    client: httpx.Client,
    profile: HardwareProfile,
    variant: Variant | None = None,
    *,
    root: Path | None = None,
    progress: ProgressFn | None = None,
    cuda_majors: frozenset[int] = frozenset(),
    with_runtime: bool = False,
    make_current: bool = True,
) -> EngineInstall:
    """Download and unpack a build (once), ask it what it can use, and make it the one
    that runs unless `make_current` is False (a build being tried). `with_runtime`: a
    CUDA build with NVIDIA's runtime next to it, where llama.cpp looks first ($ORIGIN)."""
    root = root or engines_dir()
    variant = variant or choose_variant(profile)
    build = find_build(client, profile, variant, cuda_majors, with_runtime)
    target = root / (f"{build.tag}-{variant}" + ("-runtime" if with_runtime else ""))
    if not (target / "manifest.json").exists():
        staging = root / f".staging-{build.tag}-{variant}"
        shutil.rmtree(staging, ignore_errors=True)
        for asset, url in zip(build.assets, build.urls, strict=True):
            archive = root / "downloads" / asset.filename
            download_file(client, url, archive, asset, progress)
            _extract(archive, staging)
            archive.unlink()
        server_name = _flatten_around_server(staging)
        _make_executable(staging / server_name)
        shutil.rmtree(target, ignore_errors=True)
        staging.rename(target)
        fresh = EngineInstall(tag=build.tag, variant=variant, root=target, server=target / server_name)
        write_whole(target / "manifest.json", fresh.model_dump_json(indent=2))
    installed = _with_devices(EngineInstall.model_validate_json((target / "manifest.json").read_text()))
    write_whole(target / "manifest.json", installed.model_dump_json(indent=2))
    if make_current:
        set_current(installed, root)
    return installed


def set_current(engine: EngineInstall, root: Path | None = None) -> None:
    """Make this installed build the one that runs."""
    write_whole((root or engines_dir()) / "current.json", engine.model_dump_json(indent=2))


def remove(engine: EngineInstall, root: Path | None = None) -> None:
    """Delete a build Meitapo installed (never the current one, never outside its folder)."""
    root = (root or engines_dir()).resolve()
    folder = engine.root.resolve()
    current = installed_engine(root)
    if folder.parent != root or (current is not None and current.root.resolve() == folder):
        raise EngineError(f"not removing {folder}: not a build Meitapo can remove")
    shutil.rmtree(folder, ignore_errors=True)


def cuda_trial_size(client: httpx.Client, profile: HardwareProfile) -> int | None:
    """Bytes to download to try the CUDA build with its runtime; None if there is none
    (or no answer: never raises)."""
    try:
        return find_build(client, profile, Variant.CUDA, with_runtime=True).size
    except (EngineError, httpx.HTTPError, KeyError, ValueError):
        return None


def install_best(
    client: httpx.Client,
    profile: HardwareProfile,
    *,
    root: Path | None = None,
    progress: ProgressFn | None = None,
    libraries: frozenset[str] | None = None,
) -> EngineInstall:
    """Install the build for the best accelerator here, and make sure it can use it:
    a build that lists no GPU (a CUDA build without the CUDA runtime) is replaced by
    the next one (`fallbacks`), and the notes say why. Never silently the CPU."""
    notes: list[Note] = []
    libraries = system_libraries(profile.os) if libraries is None else libraries
    first = choose_variant(profile, libraries)
    if first is Variant.VULKAN and any(Backend.CUDA in g.backends for g in profile.gpus if not g.integrated):
        notes.append(Note(
            code="engine.vulkan_without_cuda",
            message="The NVIDIA GPU runs through Vulkan: the CUDA runtime is not installed here.",
        ))  # fmt: skip
    chain = fallbacks(profile, first)
    cuda_majors = cuda_runtimes(libraries)
    for variant in chain:
        try:
            engine = install(client, profile, variant, root=root, progress=progress, cuda_majors=cuda_majors)
        except EngineError as exc:
            notes.append(Note(code="engine.build_unavailable", message=f"No {variant} build of llama.cpp: {exc}"))
            continue
        if engine.sees_its_gpu or variant is chain[-1]:
            final = engine.model_copy(update={"notes": tuple(notes)})
            write_whole((root or engines_dir()) / "current.json", final.model_dump_json(indent=2))
            return final
        assert engine.backend is not None
        notes.append(no_gpu_note(variant, engine.backend, missing_libraries(engine.root, engine.backend)))
    raise EngineError("no llama.cpp build could be installed: " + "; ".join(n.message for n in notes))


def _with_devices(engine: EngineInstall) -> EngineInstall:
    if engine.devices is not None:
        return engine
    return engine.model_copy(update={"devices": list_devices(engine.server)})


def installed_engine(root: Path | None = None) -> EngineInstall | None:
    """The engine `install` set up, else a llama-server on PATH, else None."""
    current = (root or engines_dir()) / "current.json"
    if current.exists():
        engine = EngineInstall.model_validate_json(current.read_text())
        if engine.server.exists():
            if engine.devices is None:  # installed before Meitapo asked builds
                engine = _with_devices(engine)
                if engine.devices is not None:
                    write_whole(current, engine.model_dump_json(indent=2))
            return engine
    on_path = shutil.which("llama-server")
    if on_path:
        server = Path(on_path).resolve()
        return EngineInstall(tag="system", variant=Variant.SYSTEM, root=server.parent, server=server)
    return None


def _extract(archive: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for member in z.namelist():
                if member.startswith("/") or ".." in Path(member).parts:
                    raise EngineError(f"unsafe path in archive: {member}")
            z.extractall(dest)
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="data")  # refuses absolute paths, '..', device files


def _flatten_around_server(staging: Path) -> str:
    """Archives wrap files in a folder (llama-b12902/) or not, and the CUDA runtime
    archive may use its own. Move everything next to llama-server at the top level,
    and the runtime's libraries too: llama.cpp looks for them there ($ORIGIN).
    Returns the server's file name."""
    for name in ("llama-server", "llama-server.exe"):
        found = sorted(staging.rglob(name))
        if found:
            server = found[0]
            break
    else:
        raise EngineError("the llama.cpp archive has no llama-server")
    folder = server.parent
    if folder != staging:
        for item in list(folder.iterdir()):
            item.rename(staging / item.name)
        folder.rmdir()
    for library in sorted(staging.rglob("*")):
        top = staging / library.name
        moving = library.parent != staging and _is_library(library.name) and not top.exists()
        if moving and (library.is_file() or library.is_symlink()):
            library.rename(top)
    return server.name


def _is_library(name: str) -> bool:
    return name.endswith((".dll", ".dylib")) or ".so" in name


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
