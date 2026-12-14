from __future__ import annotations

import hashlib
import io
import os
import sys
import tarfile
from pathlib import Path

import httpx
import pytest
from conftest import load_profile

from meitapo.catalog import Catalog
from meitapo.engines import llamacpp
from meitapo.engines.llamacpp import (
    EngineError,
    Variant,
    choose_variant,
    cuda_runtimes,
    parse_ldconfig,
    cudart_asset,
    find_build,
    install,
    installed_engine,
    select_asset,
)
from meitapo.engines.server import LlamaServer, free_port, server_command
from meitapo.planner import Assignment, NoFeasiblePlan, Placement, assign

FAKE_SERVER = Path(__file__).parent / "fake_llama_server.py"

# Asset names of a real build (b12902), as published.
ASSETS = [
    "cudart-llama-bin-win-cuda-12.4-x64.zip",
    "cudart-llama-bin-win-cuda-13.5-x64.zip",
    "llama-b12902-bin-macos-arm64.tar.gz",
    "llama-b12902-bin-macos-x64.tar.gz",
    "llama-b12902-bin-ubuntu-arm64.tar.gz",
    "llama-b12902-bin-ubuntu-cuda-12.8-x64.tar.gz",
    "llama-b12902-bin-ubuntu-cuda-13.5-x64.tar.gz",
    "llama-b12902-bin-ubuntu-cuda-13.5-arm64.tar.gz",
    "llama-b12902-bin-ubuntu-rocm-10.0-x64.tar.gz",
    "llama-b12902-bin-ubuntu-vulkan-x64.tar.gz",
    "llama-b12902-bin-ubuntu-x64.tar.gz",
    "llama-b12902-bin-win-cpu-x64.zip",
    "llama-b12902-bin-win-cuda-12.4-x64.zip",
    "llama-b12902-bin-win-cuda-13.5-x64.zip",
    "llama-b12902-bin-win-vulkan-x64.zip",
    "llama-b12902-ui.tar.gz",
]


# --- choosing a build -----------------------------------------------------------


@pytest.mark.parametrize(
    ("os_name", "arch", "variant", "min_cc", "expected"),
    [
        ("linux", "x86_64", Variant.CPU, None, "llama-b12902-bin-ubuntu-x64.tar.gz"),
        ("linux", "x86_64", Variant.VULKAN, None, "llama-b12902-bin-ubuntu-vulkan-x64.tar.gz"),
        ("linux", "x86_64", Variant.CUDA, 8.9, "llama-b12902-bin-ubuntu-cuda-13.5-x64.tar.gz"),
        ("linux", "x86_64", Variant.CUDA, 6.1, "llama-b12902-bin-ubuntu-cuda-12.8-x64.tar.gz"),  # Pascal
        ("linux", "x86_64", Variant.CUDA, None, "llama-b12902-bin-ubuntu-cuda-13.5-x64.tar.gz"),
        ("linux", "x86_64", Variant.ROCM, None, "llama-b12902-bin-ubuntu-rocm-10.0-x64.tar.gz"),
        ("linux", "arm64", Variant.CPU, None, "llama-b12902-bin-ubuntu-arm64.tar.gz"),
        ("darwin", "arm64", Variant.METAL, None, "llama-b12902-bin-macos-arm64.tar.gz"),
        ("darwin", "x86_64", Variant.CPU, None, "llama-b12902-bin-macos-x64.tar.gz"),
        ("windows", "x86_64", Variant.CPU, None, "llama-b12902-bin-win-cpu-x64.zip"),
        ("windows", "x86_64", Variant.CUDA, 7.0, "llama-b12902-bin-win-cuda-12.4-x64.zip"),
        ("linux", "arm64", Variant.ROCM, None, None),
    ],
)
def test_select_asset(os_name, arch, variant, min_cc, expected):
    assert select_asset(ASSETS, os_name, arch, variant, min_cc) == expected


def test_unsupported_platforms_raise():
    with pytest.raises(EngineError):
        select_asset(ASSETS, "linux", "riscv64", Variant.CPU)
    with pytest.raises(EngineError):
        select_asset(ASSETS, "freebsd", "x86_64", Variant.CPU)


def test_windows_cuda_needs_the_runtime_archive():
    assert cudart_asset(ASSETS, "llama-b12902-bin-win-cuda-13.5-x64.zip") == "cudart-llama-bin-win-cuda-13.5-x64.zip"
    assert cudart_asset(ASSETS, "llama-b12902-bin-ubuntu-x64.tar.gz") is None


CUDA13 = frozenset({"libcudart.so.13", "libcublas.so.13"})


@pytest.mark.parametrize(
    ("profile", "libraries", "variant"),
    [
        ("laptop_i7_mx150_nouveau", frozenset(), Variant.CPU),  # GPU unusable, iGPU ignored
        ("laptop_i7_mx150_nvidia", frozenset(), Variant.VULKAN),  # no CUDA runtime: Vulkan works now
        ("laptop_i7_mx150_nvidia", CUDA13, Variant.CUDA),  # the CUDA toolkit is installed
        ("workstation_rtx4090_64gb", frozenset({"libcudart.so.13"}), Variant.VULKAN),  # no cuBLAS: not usable
        ("workstation_rtx4090_64gb", CUDA13, Variant.CUDA),
        ("macbook_m3_max_64gb", frozenset(), Variant.METAL),
        ("laptop_cpu_only_8gb", CUDA13, Variant.CPU),
    ],
)
def test_variant_uses_what_is_already_set_up(profile, libraries, variant):
    assert choose_variant(load_profile(profile), libraries) is variant


def test_windows_gets_the_cuda_build_with_its_runtime():
    # llama.cpp publishes the CUDA runtime for Windows next to the build; it is installed with it.
    windows = load_profile("workstation_rtx4090_64gb").model_copy(update={"os": "windows"})
    assert choose_variant(windows, frozenset()) is Variant.CUDA


def test_an_amd_gpu_uses_rocm_only_when_it_is_installed():
    from meitapo.hardware.types import Backend, GpuVendor

    profile = load_profile("workstation_rtx4090_64gb")
    amd = profile.gpus[0].model_copy(update={
        "vendor": GpuVendor.AMD, "name": "AMD Radeon RX 7900 XTX", "backends": (Backend.ROCM, Backend.VULKAN),
    })  # fmt: skip
    profile = profile.model_copy(update={"gpus": (amd,)})
    assert choose_variant(profile, frozenset()) is Variant.VULKAN
    assert choose_variant(profile, frozenset({"libamdhip64.so.6"})) is Variant.ROCM


def test_installed_libraries_are_read():
    ldconfig = (
        "1234 libs found in cache `/etc/ld.so.cache'\n"
        "\tlibcudart.so.12 (libc6,x86-64) => /usr/local/cuda/lib64/libcudart.so.12\n"
        "\tlibcublas.so.12 (libc6,x86-64) => /usr/local/cuda/lib64/libcublas.so.12\n"
        "\tlibvulkan.so.1 (libc6,x86-64) => /lib64/libvulkan.so.1\n"
    )
    libraries = parse_ldconfig(ldconfig)
    assert "libvulkan.so.1" in libraries
    assert cuda_runtimes(libraries) == {12}
    assert cuda_runtimes(frozenset({"cudart64_13.dll", "cublas64_13.dll"})) == {13}  # Windows
    assert cuda_runtimes(frozenset({"cudart64_13.dll"})) == frozenset()


def test_a_cuda_build_for_the_installed_runtime_is_picked():
    # CUDA 12 installed, the GPU supports 13 too: the 12.8 build runs, the 13.5 one would not.
    chosen = select_asset(ASSETS, "linux", "x86_64", Variant.CUDA, 8.9, frozenset({12}))
    assert chosen == "llama-b12902-bin-ubuntu-cuda-12.8-x64.tar.gz"


# --- installing -------------------------------------------------------------------


def _fake_archive() -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, body, mode in [
            ("llama-b2/llama-server", b"#!/bin/sh\necho fake\n", 0o644),  # not executable in the archive
            ("llama-b2/libllama.so", b"lib", 0o644),
        ]:
            info = tarfile.TarInfo(name)
            info.size, info.mode = len(body), mode
            tar.addfile(info, io.BytesIO(body))
    return buffer.getvalue()


ARCHIVE = _fake_archive()


def _releases_api(request: httpx.Request) -> httpx.Response:
    if request.url.host == "api.github.com":
        page = int(request.url.params.get("page", 1))
        releases = [
            {"tag_name": "v1.1.0", "assets": [{"name": "nightly-tag.txt", "size": 1}]},  # not a build
            {"tag_name": "b3", "assets": [{"name": "llama-b3-bin-macos-arm64.tar.gz", "size": 1}]},  # no linux CPU
            {
                "tag_name": "b2",
                "assets": [
                    {
                        "name": "llama-b2-bin-ubuntu-x64.tar.gz",
                        "size": len(ARCHIVE),
                        "digest": "sha256:" + hashlib.sha256(ARCHIVE).hexdigest(),
                        "browser_download_url": "https://github.com/dl/llama-b2-bin-ubuntu-x64.tar.gz",
                    }
                ],
            },
        ]
        return httpx.Response(200, json=releases if page == 1 else [])
    return httpx.Response(200, content=ARCHIVE)


def test_find_build_skips_non_builds_and_builds_without_our_archive():
    profile = load_profile("laptop_i7_mx150_nouveau")
    with httpx.Client(transport=httpx.MockTransport(_releases_api)) as client:
        build = find_build(client, profile, Variant.CPU)
    assert build.tag == "b2"
    assert build.assets[0].sha256 == hashlib.sha256(ARCHIVE).hexdigest()


def test_install_extracts_flattens_and_records(tmp_path: Path):
    profile = load_profile("laptop_i7_mx150_nouveau")
    with httpx.Client(transport=httpx.MockTransport(_releases_api)) as client:
        engine = install(client, profile, root=tmp_path)
        again = install(client, profile, root=tmp_path)  # already there: no re-download

    assert engine == again
    assert (engine.tag, engine.variant) == ("b2", Variant.CPU)
    assert engine.server == tmp_path / "b2-cpu" / "llama-server"
    assert (tmp_path / "b2-cpu" / "libllama.so").exists()  # libraries next to the server
    assert os.access(engine.server, os.X_OK)
    assert not list((tmp_path / "downloads").iterdir())  # archive removed
    assert installed_engine(tmp_path) == engine


def _tar(entries: list[tuple[str, bytes | str]]) -> bytes:
    """A .tar.gz; a str body is a symlink to that name."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, body in entries:
            info = tarfile.TarInfo(name)
            if isinstance(body, str):
                info.type, info.linkname = tarfile.SYMTYPE, body
                tar.addfile(info)
            else:
                info.size = len(body)
                tar.addfile(info, io.BytesIO(body))
    return buffer.getvalue()


CUDA_BUILD = _tar([("llama-b2/llama-server", b"#!/bin/sh\n"), ("llama-b2/libggml-cuda.so", b"lib")])
# NVIDIA's runtime, in a folder of its own.
CUDA_RUNTIME = _tar([
    ("cudart/libcudart.so.13.0.96", b"rt"), ("cudart/libcudart.so.13", "libcudart.so.13.0.96"),
    ("cudart/libcublas.so.13", b"blas"), ("cudart/LICENSE.txt", b"nvidia"),
])  # fmt: skip


def _cuda_releases(request: httpx.Request) -> httpx.Response:
    files = {
        "llama-b2-bin-ubuntu-cuda-13.5-x64.tar.gz": CUDA_BUILD,
        "cudart-llama-b2-bin-ubuntu-cuda-13.5-x64.tar.gz": CUDA_RUNTIME,
    }
    if request.url.host == "api.github.com":
        assets = [{"name": n, "size": len(b), "browser_download_url": f"https://github.com/dl/{n}"} for n, b in files.items()]
        return httpx.Response(200, json=[{"tag_name": "b2", "assets": assets}] if request.url.params["page"] == "1" else [])
    return httpx.Response(200, content=files[request.url.path.rsplit("/", 1)[-1]])


def test_the_linux_cuda_runtime_is_found_next_to_its_build():
    names = ["llama-b9-bin-ubuntu-cuda-13.5-x64.tar.gz", "cudart-llama-b9-bin-ubuntu-cuda-13.5-x64.tar.gz"]
    assert cudart_asset(names, names[0]) == names[1]
    assert cudart_asset(names[:1], names[0]) is None


def test_a_cuda_build_is_tried_with_its_runtime_without_replacing_the_current_one(tmp_path: Path):
    laptop = load_profile("laptop_rtx4060_intel_16gb")
    folder = tmp_path / "b1-vulkan"
    current = llamacpp.EngineInstall(tag="b1", variant=Variant.VULKAN, root=folder, server=folder / "llama-server")
    current.root.mkdir()
    current.server.write_text("")
    llamacpp.set_current(current, tmp_path)
    with httpx.Client(transport=httpx.MockTransport(_cuda_releases)) as client:
        assert llamacpp.cuda_trial_size(client, laptop) == len(CUDA_BUILD) + len(CUDA_RUNTIME)
        without = find_build(client, laptop, Variant.CUDA)  # Linux: the runtime only when asked
        assert [a.filename for a in without.assets] == ["llama-b2-bin-ubuntu-cuda-13.5-x64.tar.gz"]
        trial = install(client, laptop, Variant.CUDA, root=tmp_path, with_runtime=True, make_current=False)
    assert trial.root == tmp_path / "b2-cuda-runtime"
    assert (trial.root / "libcudart.so.13").is_symlink() and (trial.root / "libcudart.so.13").read_bytes() == b"rt"
    assert (trial.root / "libcublas.so.13").exists() and (trial.root / "libggml-cuda.so").exists()
    assert installed_engine(tmp_path) == current  # still the one that runs

    with pytest.raises(llamacpp.EngineError):
        llamacpp.remove(current, tmp_path)  # never the running build
    llamacpp.set_current(trial, tmp_path)
    assert installed_engine(tmp_path).root == trial.root
    llamacpp.remove(current, tmp_path)
    assert not current.root.exists() and trial.root.exists()


def test_installed_engine_falls_back_to_path(tmp_path: Path, monkeypatch):
    fake = tmp_path / "bin" / "llama-server"
    fake.parent.mkdir()
    fake.write_text("")
    monkeypatch.setattr(llamacpp.shutil, "which", lambda name: str(fake) if name == "llama-server" else None)
    engine = installed_engine(tmp_path / "nothing-installed")
    assert engine is not None and engine.variant is Variant.SYSTEM and engine.server == fake.resolve()

    monkeypatch.setattr(llamacpp.shutil, "which", lambda name: None)
    assert installed_engine(tmp_path / "nothing-installed") is None


# --- running ------------------------------------------------------------------------


def _assignment(**overrides) -> Assignment:
    values = dict(
        model_id="qwen3-4b", model_name="Qwen3 4B", quant="Q5_K_M", placement=Placement.CPU, backend=None,
        gpu_layers=0, total_layers=36, context=16384, kv_cache_type="f16", gpu_bytes=0, cpu_bytes=1, est_decode_tps=8,
    )  # fmt: skip
    return Assignment(**(values | overrides))


def test_server_command_carries_the_plan():
    command = server_command(Path("/e/llama-server"), Path("/m/q.gguf"), _assignment(), threads=4, port=9000)
    flags = dict(zip(command[1::2], command[2::2], strict=False))
    assert command[0] == "/e/llama-server"
    assert flags["--model"] == "/m/q.gguf"
    assert flags["--ctx-size"] == "16384"
    assert flags["--n-gpu-layers"] == "0"
    assert flags["--threads"] == "4"
    assert flags["--host"] == "127.0.0.1" and flags["--port"] == "9000"
    assert "--cache-type-k" not in command and "--no-webui" not in command


def test_quantised_kv_cache_turns_on_flash_attention():
    a = _assignment(kv_cache_type="q8_0", placement=Placement.GPU, gpu_layers=36)
    command = server_command(Path("s"), Path("m"), a, threads=8, port=1, webui=False)
    joined = " ".join(command)
    assert "--cache-type-k q8_0 --cache-type-v q8_0 --flash-attn on" in joined
    assert "--n-gpu-layers 37" in joined  # 36 layers and the output layer
    assert command[-1] == "--no-webui"


def test_every_planned_layer_is_on_the_gpu():
    """llama.cpp counts the output layer as one more and fills from the last layer down:
    `-ngl 32` of 32 layers left layer 0 and its cache in RAM, and every token crossed to
    the CPU (Qwen3.5 9B: 39.0 tok/s, 44.7 with -ngl 33)."""
    from meitapo.engines.server import engine_layers

    assert engine_layers(_assignment(placement=Placement.GPU, gpu_layers=32)) == 33
    assert engine_layers(_assignment(placement=Placement.SPLIT, gpu_layers=20)) == 21  # 20 layers, the output
    assert engine_layers(_assignment(placement=Placement.CPU, gpu_layers=0)) == 0


def test_experts_kept_on_the_cpu_reach_the_server_command():
    a = _assignment(placement=Placement.SPLIT, gpu_layers=24, cpu_expert_layers=13)
    joined = " ".join(server_command(Path("s"), Path("m"), a, threads=8, port=1))
    assert "--n-gpu-layers 25" in joined and "--n-cpu-moe 13" in joined
    assert "--n-cpu-moe" not in server_command(Path("s"), Path("m"), _assignment(), threads=8, port=1)


def test_tuned_settings_reach_the_server_command():
    from meitapo.calibration import EngineFlags

    tuned = EngineFlags(flash_attn="off", threads_batch=8)
    joined = " ".join(server_command(Path("s"), Path("m"), _assignment(), threads=4, port=1, flags=tuned))
    assert "--flash-attn off" in joined and "--threads-batch 8" in joined
    default = " ".join(server_command(Path("s"), Path("m"), _assignment(), threads=4, port=1, flags=EngineFlags()))
    assert "--flash-attn" not in default and "--threads-batch" not in default  # llama.cpp decides
    quantised = _assignment(kv_cache_type="q8_0")
    joined = " ".join(server_command(Path("s"), Path("m"), quantised, threads=4, port=1, flags=tuned))
    assert "--flash-attn on" in joined and "--flash-attn off" not in joined  # q8_0 needs it


def test_tuning_tries_what_can_matter_and_keeps_the_fastest_agent_step():
    from meitapo.calibration import EngineFlags
    from meitapo.engines.bench import Speeds
    from meitapo.engines.tuning import candidates, fastest, step_seconds

    laptop = candidates("cpu", "f16", physical_cores=4, logical_cores=8)
    assert [(f.flash_attn, f.threads_batch) for f in laptop] == [("off", None), ("off", 8), ("on", None), ("on", 8)]
    assert [f.flash_attn for f in candidates("cpu", "q8_0", 4, 8)] == ["on", "on"]  # a quantised cache needs it
    assert [f.threads_batch for f in candidates("gpu", "f16", 8, 16)] == [None, None]  # the GPU does the work

    def speeds(prefill: float, decode: float) -> Speeds:
        return Speeds(short_context=50, short_decode_tps=decode * 2, long_context=1100, long_decode_tps=decode,
                      prompt_tokens=1024, prefill_tps=prefill)  # fmt: skip

    # Measured on a 2017 laptop: flash attention reads prompts faster but writes slower.
    off, on = EngineFlags(flash_attn="off"), EngineFlags(flash_attn="on")
    assert step_seconds(speeds(15, 3.6)) == pytest.approx(800 / 15 + 80 / 3.6)
    assert fastest([(off, speeds(15, 3.6)), (on, speeds(17.7, 2.3))]) == off  # slower writing costs more than faster reading saves
    assert fastest([(off, speeds(10, 3.6)), (on, speeds(20, 3.0))]) == on


def _fake_server(tmp_path: Path, *extra: str) -> LlamaServer:
    port = free_port()
    command = [sys.executable, str(FAKE_SERVER), "--port", str(port), *extra]
    return LlamaServer(command, host="127.0.0.1", port=port, log_path=tmp_path / "server.log")


def test_server_waits_for_the_model_to_load_and_stops(tmp_path: Path):
    server = _fake_server(tmp_path, "--load-seconds", "0.6")
    with server:
        assert server.running
        assert httpx.get(f"{server.base_url}/health").status_code == 200
    assert not server.running


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG is Linux-only")
def test_server_started_from_a_short_lived_thread_keeps_running(tmp_path: Path):
    # Regression: the kill-with-parent signal follows the starting *thread*.
    import threading
    import time

    server = _fake_server(tmp_path)
    worker = threading.Thread(target=server.start)
    worker.start()
    worker.join()
    time.sleep(0.8)
    try:
        assert server.running
        assert httpx.get(f"{server.base_url}/health").status_code == 200
    finally:
        server.stop()


def test_a_restarted_server_is_a_new_process_on_the_same_address(tmp_path: Path):
    """After the computer slept (engines/sleep.py): an address a long check holds still
    reaches the model."""
    server = _fake_server(tmp_path)
    with server:
        url, before = server.base_url, server._process.pid
        server.restart(timeout=20)
        assert server.running and server.base_url == url and server._process.pid != before
        assert httpx.get(f"{url}/health").status_code == 200


def test_a_process_stuck_in_the_driver_never_hangs_a_stop(tmp_path: Path):
    """After a failed resume a process can sit in a GPU driver call where even a kill
    waits: a stop (and a restart) says so instead of waiting for good, and nothing is
    started while it holds its port and memory."""
    import subprocess

    class Stuck:
        pid = 4242

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            pass

        def kill(self) -> None:
            pass

        def wait(self, timeout: float | None = None) -> int:
            assert timeout is not None  # never without a limit
            raise subprocess.TimeoutExpired("llama-server", timeout)

    server = LlamaServer(["llama-server"], host="127.0.0.1", port=1, log_path=tmp_path / "server.log")
    server._process = Stuck()  # type: ignore[assignment]
    with pytest.raises(EngineError, match="did not end"):
        server.stop(timeout=1)
    started = []
    server.start = lambda timeout=600.0: started.append(timeout)  # type: ignore[method-assign]
    with pytest.raises(EngineError, match="did not end"):
        server.restart(timeout=1)
    assert started == []


def test_sleep_is_the_time_one_clock_ran_and_the_other_did_not():
    from meitapo.engines.sleep import SleepWatch

    clocks = {"awake": 1000.0, "still": 500.0}
    watch = SleepWatch(lambda: (clocks["awake"], clocks["still"]))
    clocks["awake"] += 2.0
    clocks["still"] += 2.0
    assert watch.slept() == 0.0  # two seconds awake
    clocks["awake"] += 1017.0  # 22:14:50 -> 22:31:49, the lid closed
    clocks["still"] += 2.0
    assert watch.slept() == pytest.approx(1015.0)
    assert watch.slept() == 0.0  # counted once


def test_a_model_in_a_gpus_own_memory_is_the_one_sleep_may_lose():
    from meitapo.engines.sleep import lost_in_sleep
    from meitapo.hardware.types import Backend

    assert not lost_in_sleep(_assignment())  # in RAM
    assert lost_in_sleep(_assignment(placement=Placement.GPU, backend=Backend.CUDA, gpu_layers=36))
    assert lost_in_sleep(_assignment(placement=Placement.SPLIT, backend=Backend.VULKAN, gpu_layers=20))
    assert not lost_in_sleep(_assignment(placement=Placement.GPU, backend=Backend.METAL, gpu_layers=36))  # the same RAM


def test_server_crash_reports_the_log(tmp_path: Path):
    server = _fake_server(tmp_path, "--crash")
    with pytest.raises(EngineError, match="failed to load model"):
        server.start(timeout=20)


def test_server_that_never_loads_times_out_and_is_killed(tmp_path: Path):
    server = _fake_server(tmp_path, "--load-seconds", "60")
    with pytest.raises(EngineError, match="did not become ready"):
        server.start(timeout=1.0)
    assert not server.running


# --- planning a single model ----------------------------------------------------------


def test_assign_gives_a_lone_model_the_longest_context(catalog: Catalog):
    a = assign(load_profile("laptop_i7_mx150_nouveau"), catalog, "qwen3-0.6b", "Q4_K_M")
    assert (a.model_id, a.quant, a.placement, a.context) == ("qwen3-0.6b", "Q4_K_M", Placement.CPU, 32768)


def test_assign_rejects_unknown_quant_and_models_that_do_not_fit(catalog: Catalog):
    profile = load_profile("laptop_i7_mx150_nouveau")
    with pytest.raises(NoFeasiblePlan):
        assign(profile, catalog, "qwen3-0.6b", "Q2_K")
    with pytest.raises(NoFeasiblePlan):
        assign(profile, catalog, "gpt-oss-120b", "MXFP4")


def test_only_a_kill_by_the_system_reads_as_out_of_memory():
    import signal

    from meitapo.engines.server import killed_for_memory

    assert killed_for_memory(-signal.SIGKILL)
    assert not killed_for_memory(-signal.SIGTERM)  # how Meitapo stops it
    assert not killed_for_memory(1) and not killed_for_memory(None)


@pytest.mark.skipif(os.name != "posix", reason="POSIX nice")
def test_a_model_given_part_of_the_machine_runs_at_a_lower_priority():
    import subprocess

    from meitapo.engines.server import LOW_PRIORITY, lower_priority

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(5)"])
    try:
        before = os.getpriority(os.PRIO_PROCESS, child.pid)
        lower_priority(child.pid)
        assert os.getpriority(os.PRIO_PROCESS, child.pid) == max(before, LOW_PRIORITY)
        lower_priority(child.pid)  # twice: still the same, never higher
        assert os.getpriority(os.PRIO_PROCESS, child.pid) == max(before, LOW_PRIORITY)
    finally:
        child.kill()
        child.wait()
    lower_priority(child.pid)  # ended: nothing happens
