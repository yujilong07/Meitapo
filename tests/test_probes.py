from __future__ import annotations

from pathlib import Path

from meitapo.hardware import detect
from meitapo.hardware.probes import (
    apple_chip_bandwidth_gbs,
    apple_gpu_working_set_bytes,
    merge_gpus,
    normalise_arch,
    parse_lspci_mm,
    parse_nvidia_smi,
    parse_proc_cpuinfo,
    scan_linux_pci_gpus,
)
from meitapo.hardware.types import Backend, GiB, GpuInfo, GpuVendor, MiB

X86_CPUINFO = """\
processor\t: 0
vendor_id\t: GenuineIntel
cpu family\t: 6
model\t\t: 142
model name\t: Intel(R) Core(TM) i7-8550U CPU @ 1.80GHz
flags\t\t: fpu vme sse sse2 ssse3 fma sse4_1 sse4_2 avx f16c avx2 avx512f
processor\t: 1
model name\t: Intel(R) Core(TM) i7-8550U CPU @ 1.80GHz
"""

ARM_CPUINFO = """\
processor\t: 0
BogoMIPS\t: 108.00
Features\t: fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid asimdrdm lrcpc dcpop asimddp
CPU part\t: 0xd0b

Model\t\t: Raspberry Pi 5 Model B Rev 1.0
"""


def test_cpuinfo_x86_uses_model_name_not_numeric_model():
    name, features = parse_proc_cpuinfo(X86_CPUINFO)
    assert name == "Intel(R) Core(TM) i7-8550U CPU @ 1.80GHz"
    assert features == ("avx", "avx2", "avx512f", "f16c", "fma")


def test_cpuinfo_arm_maps_asimd_to_neon():
    name, features = parse_proc_cpuinfo(ARM_CPUINFO)
    assert name == "Raspberry Pi 5 Model B Rev 1.0"
    assert features == ("dotprod", "neon")


def test_normalise_arch():
    assert normalise_arch("AMD64") == "x86_64"
    assert normalise_arch("aarch64") == "arm64"
    assert normalise_arch("riscv64") == "riscv64"


def test_nvidia_smi_parses_rows_and_tolerates_missing_values():
    text = (
        "00000000:01:00.0, NVIDIA GeForce RTX 3060, 12288, 11800, 580.95.05, 8.6\n"
        "00000000:02:00.0, NVIDIA GeForce RTX 3090, [N/A], [N/A], 580.95.05\n"
    )
    first, second = parse_nvidia_smi(text)
    assert first.name == "NVIDIA GeForce RTX 3060"
    assert first.vram_bytes == 12288 * MiB
    assert first.vram_free_bytes == 11800 * MiB
    assert first.pci_slot == "0000:01:00.0"
    assert Backend.CUDA in first.backends
    assert first.compute_capability == 8.6
    assert second.vram_bytes is None
    assert second.compute_capability is None  # legacy query without compute_cap


def test_lspci_names_prefer_bracketed_marketing_name():
    text = (
        '0000:00:02.0 "VGA compatible controller" "Intel Corporation" "UHD Graphics 620" -r07 -p00 '
        '"ASUSTeK Computer Inc." "Device 158e"\n'
        '0000:01:00.0 "3D controller" "NVIDIA Corporation" "GP108M [GeForce MX150]" -ra1 -p00 '
        '"ASUSTeK Computer Inc." "Device 1c20"\n'
    )
    assert parse_lspci_mm(text) == {
        "0000:00:02.0": "UHD Graphics 620",
        "0000:01:00.0": "GeForce MX150",
    }


def _fake_pci_device(root: Path, slot: str, pci_class: str, vendor: str, device: str, driver: str, **extra: str):
    dev = root / "bus" / "pci" / "devices" / slot
    dev.mkdir(parents=True)
    (dev / "class").write_text(pci_class + "\n")
    (dev / "vendor").write_text(vendor + "\n")
    (dev / "device").write_text(device + "\n")
    driver_dir = root / "bus" / "pci" / "drivers" / driver
    driver_dir.mkdir(parents=True, exist_ok=True)
    (dev / "driver").symlink_to(driver_dir)
    for name, value in extra.items():
        (dev / name).write_text(value + "\n")


def test_sysfs_scan_classifies_each_vendor(tmp_path: Path):
    sys_root, dev_root = tmp_path / "sys", tmp_path / "dev"
    dev_root.mkdir()
    (dev_root / "kfd").touch()  # ROCm compute device present
    _fake_pci_device(sys_root, "0000:00:02.0", "0x030000", "0x8086", "0x5917", "i915")
    _fake_pci_device(sys_root, "0000:01:00.0", "0x030200", "0x10de", "0x1d10", "nouveau")
    _fake_pci_device(
        sys_root, "0000:03:00.0", "0x030000", "0x1002", "0x744c", "amdgpu",
        mem_info_vram_total=str(16 * GiB), mem_info_vram_used=str(1 * GiB),
    )  # fmt: skip
    _fake_pci_device(sys_root, "0000:00:1f.3", "0x040300", "0x8086", "0x9dc8", "snd_hda_intel")  # audio

    gpus = scan_linux_pci_gpus(sys_root, dev_root, names={"0000:01:00.0": "GeForce MX150"})
    intel, nvidia, amd = gpus

    assert intel.vendor is GpuVendor.INTEL and intel.integrated
    assert intel.backends == (Backend.VULKAN,)

    assert nvidia.name == "NVIDIA GeForce MX150"
    assert not nvidia.usable
    assert [n.code for n in nvidia.notes] == ["gpu.nvidia.nouveau"]

    assert not amd.integrated
    assert amd.backends == (Backend.ROCM, Backend.VULKAN)
    assert amd.vram_bytes == 16 * GiB
    assert amd.vram_free_bytes == 15 * GiB


def test_sysfs_scan_without_pci_tree_returns_nothing(tmp_path: Path):
    assert scan_linux_pci_gpus(tmp_path, tmp_path) == []


def test_merge_prefers_nvidia_smi_for_the_same_slot():
    from_sysfs = [
        GpuInfo(vendor=GpuVendor.INTEL, name="Intel iGPU", integrated=True, pci_slot="0000:00:02.0"),
        GpuInfo(vendor=GpuVendor.NVIDIA, name="NVIDIA GPU", integrated=False, driver="nvidia", pci_slot="0000:01:00.0"),
    ]
    from_smi = parse_nvidia_smi("00000000:01:00.0, NVIDIA GeForce RTX 4090, 24564, 24000, 580.95.05\n")
    merged = merge_gpus(from_sysfs, from_smi)
    assert [g.name for g in merged] == ["Intel iGPU", "NVIDIA GeForce RTX 4090"]


def test_apple_tables():
    assert apple_chip_bandwidth_gbs("Apple M3 Max") == 300
    assert apple_chip_bandwidth_gbs("Apple M2") == 100
    assert apple_chip_bandwidth_gbs("Apple M9 Pro") == 200  # unknown generation: tier default
    assert apple_chip_bandwidth_gbs("Intel(R) Core(TM) i9") is None
    assert apple_gpu_working_set_bytes(16 * GiB) == int(16 * GiB * 0.67)
    assert apple_gpu_working_set_bytes(64 * GiB) == int(64 * GiB * 0.75)


def test_detect_on_this_machine_never_raises(tmp_path: Path):
    profile = detect(models_path=tmp_path / "models")
    assert profile.memory.total_bytes > 0
    assert profile.cpu.logical_cores >= profile.cpu.physical_cores >= 1
    assert profile.disk_free_bytes is not None
