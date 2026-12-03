"""Which GPUs a llama.cpp build can really use, and planning only with those.

Seen on an RTX 4060 laptop: the CUDA build listed no devices (the CUDA 13 runtime was
not installed), so everything ran on the CPU at a fifth of the speed, and what the plan
put in VRAM went to RAM until the system killed the model.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from conftest import load_profile

from meitapo.catalog import Catalog
from meitapo.engines import llamacpp
from meitapo.engines.devices import (
    EngineDevice,
    confirmed_profile,
    device_args,
    matches,
    parse_devices,
    parse_missing,
)
from meitapo.engines.llamacpp import EngineInstall, Variant, fallbacks, install_best
from meitapo.hardware.types import Backend, MiB
from meitapo.planner import Placement, plan

LAPTOP = "laptop_rtx4060_intel_16gb"
VULKAN_LISTING = """load_backend: loaded Vulkan backend
Available devices:
  Vulkan0: Intel(R) Graphics (ADL GT2) (11775 MiB, 4751 MiB free)
  Vulkan1: NVIDIA GeForce RTX 4060 Laptop GPU (8188 MiB, 7793 MiB free)
"""
CUDA_LISTING = "Available devices:\n  CUDA0: NVIDIA GeForce RTX 4060 Laptop GPU (8188 MiB, 7900 MiB free)\n"
NO_DEVICES = "Available devices:\n  (none)\n"


def devices(text: str) -> tuple[EngineDevice, ...]:
    return parse_devices(text)


# --- asking the build ------------------------------------------------------------------


def test_the_build_lists_its_devices():
    found = devices(VULKAN_LISTING)
    assert [(d.name, d.backend) for d in found] == [("Vulkan0", Backend.VULKAN), ("Vulkan1", Backend.VULKAN)]
    assert found[1].description == "NVIDIA GeForce RTX 4060 Laptop GPU"
    assert found[1].total_bytes == 8188 * MiB and found[1].free_bytes == 7793 * MiB
    assert devices(NO_DEVICES) == ()
    assert devices("error: unknown argument --list-devices") == ()  # nothing listed
    assert devices("Available devices:\n  MTL0: Apple M3 Max\n")[0].backend == Backend.METAL
    assert devices("Available devices:\n  RPC0: somewhere\n")[0].backend is None  # not planned for


def test_what_a_backend_cannot_load_is_named():
    ldd = (
        "\tlibggml-base.so.1 => /x/libggml-base.so.1 (0x7f)\n"
        "\tlibcudart.so.13 => not found\n\tlibcublas.so.13 => not found\n"
        "\tlibcuda.so.1 => /lib64/libcuda.so.1 (0x7f)\n"
    )
    assert parse_missing(ldd) == ("libcudart.so.13", "libcublas.so.13")


@pytest.mark.parametrize(
    ("profile", "gpu", "description", "expected"),
    [
        (LAPTOP, 1, "NVIDIA GeForce RTX 4060 Laptop GPU", True),
        (LAPTOP, 0, "Intel(R) Graphics (ADL GT2)", True),  # no model number: vendor
        (LAPTOP, 1, "Intel(R) Graphics (ADL GT2)", False),
        ("server_2x_rtx3090_128gb", 0, "NVIDIA GeForce RTX 3090", True),
        ("workstation_rtx4090_64gb", 0, "NVIDIA GeForce RTX 3090", False),
        ("macbook_m3_max_64gb", 0, "Apple M3 Max", True),
        ("laptop_i7_mx150_nvidia", 0, "Intel(R) UHD Graphics 620 (KBL GT2)", True),
    ],
)
def test_a_device_is_matched_to_the_gpu_it_is(profile: str, gpu: int, description: str, expected: bool):
    device = EngineDevice(name="X0", backend=Backend.VULKAN, description=description)
    assert matches(load_profile(profile).gpus[gpu], device) is expected


# --- planning with what the build confirmed ---------------------------------------------


def test_a_build_that_sees_no_gpu_plans_for_the_cpu():
    laptop = load_profile(LAPTOP)
    assert plan(laptop, Catalog.load_default()).main.placement is not Placement.CPU  # what the probe suggests
    blind = confirmed_profile(laptop, devices(NO_DEVICES))
    assert not any(g.usable for g in blind.gpus)
    assert plan(blind, Catalog.load_default()).main.placement is Placement.CPU


def test_the_vulkan_build_plans_the_discrete_gpu_with_vulkan():
    seen = confirmed_profile(load_profile(LAPTOP), devices(VULKAN_LISTING))
    nvidia = seen.gpus[1]
    assert nvidia.backends == (Backend.VULKAN,)  # not CUDA: this build has no CUDA
    main = plan(seen, Catalog.load_default()).main
    assert main.backend is Backend.VULKAN and main.placement is not Placement.CPU


def test_an_unknown_build_changes_nothing():
    laptop = load_profile(LAPTOP)
    assert confirmed_profile(laptop, None) == laptop


def test_the_server_uses_only_the_planned_gpu():
    seen = confirmed_profile(load_profile(LAPTOP), devices(VULKAN_LISTING))
    # Without --device llama.cpp would also put layers on the Intel GPU, whose memory is RAM.
    assert device_args(seen, devices(VULKAN_LISTING), Backend.VULKAN, on_gpu=True) == ["--device", "Vulkan1"]
    assert device_args(seen, devices(VULKAN_LISTING), Backend.VULKAN, on_gpu=False) == ["--device", "none"]
    assert device_args(seen, None, Backend.VULKAN, on_gpu=True) == []  # unknown build: llama.cpp decides


def test_two_equal_gpus_are_both_used():
    listing = devices("Available devices:\n  CUDA0: NVIDIA GeForce RTX 3090\n  CUDA1: NVIDIA GeForce RTX 3090\n")
    server = load_profile("server_2x_rtx3090_128gb")
    assert device_args(server, listing, Backend.CUDA, on_gpu=True) == ["--device", "CUDA0,CUDA1"]


def test_unified_memory_uses_its_integrated_gpu():
    mac = load_profile("macbook_m3_max_64gb")
    listing = devices("Available devices:\n  MTL0: Apple M3 Max\n")
    assert device_args(mac, listing, Backend.METAL, on_gpu=True) == ["--device", "MTL0"]


# --- installing a build that sees the GPU ---------------------------------------------------


def test_builds_fall_back_to_vulkan_then_the_cpu():
    assert fallbacks(load_profile(LAPTOP), Variant.CUDA) == [Variant.CUDA, Variant.VULKAN, Variant.CPU]
    assert fallbacks(load_profile("laptop_cpu_only_8gb"), Variant.CPU) == [Variant.CPU]
    # Only an integrated GPU has Vulkan: it shares RAM, so no Vulkan step for it.
    only_cuda = load_profile(LAPTOP)
    nvidia = only_cuda.gpus[1].model_copy(update={"backends": (Backend.CUDA,)})
    only_cuda = only_cuda.model_copy(update={"gpus": (only_cuda.gpus[0], nvidia)})
    assert fallbacks(only_cuda, Variant.CUDA) == [Variant.CUDA, Variant.CPU]


def _engine(tmp_path: Path, variant: Variant, listing: str) -> EngineInstall:
    return EngineInstall(
        tag="b1", variant=variant, root=tmp_path / variant, server=tmp_path / variant / "llama-server",
        devices=devices(listing),
    )  # fmt: skip


CUDA13 = frozenset({"libcudart.so.13", "libcublas.so.13"})


def test_without_the_cuda_runtime_vulkan_is_installed_and_says_why(tmp_path: Path, monkeypatch):
    tried = []

    def install(client, profile, variant, **kw):
        tried.append(variant)
        return _engine(tmp_path, variant, VULKAN_LISTING)

    monkeypatch.setattr(llamacpp, "install", install)
    engine = install_best(httpx.Client(), load_profile(LAPTOP), root=tmp_path, libraries=frozenset())
    assert tried == [Variant.VULKAN]  # no 230 MB CUDA build that could not run anyway
    assert engine.variant is Variant.VULKAN and engine.sees_its_gpu
    assert [n.code for n in engine.notes] == ["engine.vulkan_without_cuda"]


def test_a_cuda_build_that_still_sees_no_gpu_is_replaced_by_vulkan(tmp_path: Path, monkeypatch):
    builds = {Variant.CUDA: NO_DEVICES, Variant.VULKAN: VULKAN_LISTING}
    tried = []

    def install(client, profile, variant, **kw):
        tried.append((variant, kw.get("cuda_majors")))
        return _engine(tmp_path, variant, builds[variant])

    monkeypatch.setattr(llamacpp, "install", install)
    monkeypatch.setattr(llamacpp, "missing_libraries", lambda root, backend: ("libcudart.so.13",))
    engine = install_best(httpx.Client(), load_profile(LAPTOP), root=tmp_path, libraries=CUDA13)
    assert tried == [(Variant.CUDA, {13}), (Variant.VULKAN, {13})]  # the build for the installed CUDA 13
    assert engine.variant is Variant.VULKAN and engine.sees_its_gpu
    assert [n.code for n in engine.notes] == ["engine.build_sees_no_gpu"]
    assert "libcudart.so.13" in engine.notes[0].message  # says why, never silently the CPU
    assert EngineInstall.model_validate_json((tmp_path / "current.json").read_text()) == engine


def test_a_build_that_works_is_kept(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        llamacpp, "install", lambda client, profile, variant, **kw: _engine(tmp_path, variant, CUDA_LISTING)
    )
    engine = install_best(httpx.Client(), load_profile(LAPTOP), root=tmp_path, libraries=CUDA13)
    assert engine.variant is Variant.CUDA and engine.notes == ()  # the toolkit was already there


def test_when_no_build_sees_the_gpu_the_cpu_build_runs_and_says_so(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        llamacpp, "install", lambda client, profile, variant, **kw: _engine(tmp_path, variant, NO_DEVICES)
    )
    monkeypatch.setattr(llamacpp, "missing_libraries", lambda root, backend: ())
    engine = install_best(httpx.Client(), load_profile(LAPTOP), root=tmp_path, libraries=CUDA13)
    assert engine.variant is Variant.CPU and engine.sees_its_gpu  # nothing to see for a CPU build
    assert [n.code for n in engine.notes] == ["engine.build_sees_no_gpu", "engine.build_sees_no_gpu"]
