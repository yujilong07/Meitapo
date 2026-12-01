"""Command-line entry point: `meitapo hw` and `meitapo plan`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from meitapo.catalog import Catalog
from meitapo.hardware import HardwareProfile, detect
from meitapo.hardware.types import GiB
from meitapo.planner import Assignment, NoFeasiblePlan, Preferences, RuntimePlan, SpeedPreference, plan


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="meitapo", description="Local-first agent harness for local LLMs.")
    commands = parser.add_subparsers(dest="command", required=True)

    hw = commands.add_parser("hw", help="detect this machine's hardware")
    hw.add_argument("--json", action="store_true", help="print the profile as JSON")

    pl = commands.add_parser("plan", help="choose models and settings for this (or another) machine")
    pl.add_argument("--profile", type=Path, help="use a saved hardware profile (JSON) instead of detecting")
    pl.add_argument("--speed", choices=[s.value for s in SpeedPreference], default=SpeedPreference.BALANCED.value)
    pl.add_argument("--json", action="store_true", help="print the plan as JSON")

    args = parser.parse_args(argv)
    if args.command == "hw":
        profile = detect()
        print(profile.model_dump_json(indent=2) if args.json else format_profile(profile))
        return 0

    profile = HardwareProfile.model_validate_json(args.profile.read_text()) if args.profile else detect()
    try:
        result = plan(profile, Catalog.load_default(), Preferences(speed=SpeedPreference(args.speed)))
    except NoFeasiblePlan as exc:
        print(f"No plan: {exc}")
        return 1
    if args.json:
        print(json.dumps(result.model_dump(mode="json"), indent=2))
    else:
        print(format_profile(profile))
        print()
        print(format_plan(result))
    return 0


def _gib(n: int | None) -> str:
    return "unknown" if n is None else f"{n / GiB:.1f} GiB"


def format_profile(p: HardwareProfile) -> str:
    lines = ["Hardware", f"  OS:   {p.os}"]
    features = ", ".join(p.cpu.features) or "none detected"
    lines.append(
        f"  CPU:  {p.cpu.name} — {p.cpu.physical_cores} cores / {p.cpu.logical_cores} threads, "
        f"{p.cpu.arch} ({features})"
    )
    lines.append(f"  RAM:  {_gib(p.memory.total_bytes)} total, {_gib(p.memory.available_bytes)} available")
    for gpu in p.gpus:
        kind = "integrated" if gpu.integrated else "discrete"
        status = ", ".join(b.value for b in gpu.backends) if gpu.usable else "NOT usable for inference"
        if gpu.usable and gpu.integrated and not p.unified_memory:
            status += " (integrated GPUs are not used yet)"
        vram = f", VRAM {_gib(gpu.vram_bytes)}" if gpu.vram_bytes else ""
        lines.append(f"  GPU:  {gpu.name} — {kind}{vram}, driver {gpu.driver or 'none'} — {status}")
        lines.extend(f"        ! {note.message}" for note in gpu.notes)
    if not p.gpus:
        lines.append("  GPU:  none detected")
    if p.unified_memory:
        lines.append("  Memory is unified (shared by CPU and GPU).")
    lines.append(f"  Disk: {_gib(p.disk_free_bytes)} free for models")
    lines.extend(f"  ! {note.message}" for note in p.notes)
    return "\n".join(lines)


def _format_assignment(a: Assignment) -> str:
    where = {
        "gpu": f"GPU ({a.backend})",
        "split": f"{a.gpu_layers}/{a.total_layers} layers on GPU ({a.backend}), rest on CPU",
        "cpu": "CPU",
    }[a.placement.value]
    memory = []
    if a.gpu_bytes:
        memory.append(f"{_gib(a.gpu_bytes)} VRAM")
    memory.append(f"{_gib(a.cpu_bytes)} RAM")
    return (
        f"{a.model_name} {a.quant} — {where}, context {a.context} ({a.kv_cache_type} KV), "
        f"{' + '.join(memory)}, ~{a.est_decode_tps:.1f} tok/s"
    )


def format_plan(r: RuntimePlan) -> str:
    lines = [
        "Plan",
        f"  Budget:   {_gib(r.ram_budget_bytes)} RAM" + (f", {_gib(r.gpu_budget_bytes)} GPU" if r.gpu_budget_bytes else ""),
        f"  Main:     {_format_assignment(r.main)}",
        f"  Guard:    {r.guard_mode.value}" + (f" — {_format_assignment(r.guard)}" if r.guard else ""),
        f"  Reviewer: {r.reviewer_mode.value}" + (f" — {_format_assignment(r.reviewer)}" if r.reviewer else ""),
    ]
    for preference, alt in r.alternatives.items():
        lines.append(f"  With --speed {preference.value}: {_format_assignment(alt)}")
    lines.append("Why")
    lines.extend(f"  - {note.message}" for note in r.notes)
    return "\n".join(lines)
