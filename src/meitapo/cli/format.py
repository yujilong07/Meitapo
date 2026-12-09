"""Human-readable output for the CLI."""

from __future__ import annotations

from meitapo.catalog.spec import ModelSpec
from meitapo.hardware import HardwareProfile
from meitapo.hardware.types import GiB
from meitapo.models.store import InstalledModel
from meitapo.planner import Assignment, RuntimePlan
from meitapo.planner.speed import WORKING_CONTEXT


def gib(n: int | None) -> str:
    return "unknown" if n is None else f"{n / GiB:.1f} GiB"


def gb(n: int) -> str:
    return f"{n / 1e9:.2f} GB"


def format_profile(p: HardwareProfile) -> str:
    lines = ["Hardware", f"  OS:   {p.os}"]
    features = ", ".join(p.cpu.features) or "none detected"
    lines.append(
        f"  CPU:  {p.cpu.name} — {p.cpu.physical_cores} cores / {p.cpu.logical_cores} threads, "
        f"{p.cpu.arch} ({features})"
    )
    lines.append(f"  RAM:  {gib(p.memory.total_bytes)} total, {gib(p.memory.available_bytes)} available")
    for gpu in p.gpus:
        kind = "integrated" if gpu.integrated else "discrete"
        status = ", ".join(b.value for b in gpu.backends) if gpu.usable else "NOT usable for inference"
        if gpu.usable and gpu.integrated and not p.unified_memory:
            status += " (integrated GPUs are not used yet)"
        vram = f", VRAM {gib(gpu.vram_bytes)}" if gpu.vram_bytes else ""
        lines.append(f"  GPU:  {gpu.name} — {kind}{vram}, driver {gpu.driver or 'none'} — {status}")
        lines.extend(f"        ! {note.message}" for note in gpu.notes)
    if not p.gpus:
        lines.append("  GPU:  none detected")
    if p.unified_memory:
        lines.append("  Memory is unified (shared by CPU and GPU).")
    lines.append(f"  Disk: {gib(p.disk_free_bytes)} free for models")
    lines.extend(f"  ! {note.message}" for note in p.notes)
    return "\n".join(lines)


def format_assignment(a: Assignment) -> str:
    where = {
        "gpu": f"GPU ({a.backend})",
        "experts": f"GPU ({a.backend}) but the experts of {a.cpu_expert_layers}/{a.total_layers} layers on CPU",
        "split": f"{a.gpu_layers}/{a.total_layers} layers on GPU ({a.backend}), rest on CPU",
        "cpu": "CPU",
    }["experts" if a.cpu_expert_layers else a.placement.value]
    memory = []
    if a.gpu_bytes:
        memory.append(f"{gib(a.gpu_bytes)} VRAM")
    memory.append(f"{gib(a.cpu_bytes)} RAM")
    speed = f"~{a.est_decode_tps:.1f} tok/s"
    if a.est_decode_tps_empty and a.est_decode_tps_empty > a.est_decode_tps * 1.1:
        speed = f"~{a.est_decode_tps_empty:.1f} -> {a.est_decode_tps:.1f} tok/s"
    prefill = f", prompt ~{a.est_prefill_tps:.0f} tok/s" if a.est_prefill_tps else ""
    return (
        f"{a.model_name} {a.quant} — {where}, context {a.context} ({a.kv_cache_type} KV), "
        f"{' + '.join(memory)}, {speed}{prefill}"
    )


def format_plan(r: RuntimePlan, installed: set[tuple[str, str]] | None = None) -> str:
    def status(a: Assignment) -> str:
        if installed is None:
            return ""
        if (a.model_id, a.quant) in installed:
            return "  [installed]"
        return f"  [not downloaded: meitapo models pull {a.model_id} --quant {a.quant}]"

    lines = [
        "Plan",
        f"  Budget:   {gib(r.ram_budget_bytes)} RAM" + (f", {gib(r.gpu_budget_bytes)} GPU" if r.gpu_budget_bytes else ""),
        f"  Main:     {format_assignment(r.main)}{status(r.main)}",
        f"  Guard:    {r.guard_mode.value}" + (f" — {format_assignment(r.guard)}{status(r.guard)}" if r.guard else ""),
        f"  Reviewer: {r.reviewer_mode.value}"
        + (f" — {format_assignment(r.reviewer)}{status(r.reviewer)}" if r.reviewer else ""),
    ]
    for preference, alt in r.alternatives.items():
        lines.append(f"  With --speed {preference.value}: {format_assignment(alt)}")
    lines.append(f"  (generation: empty context -> {WORKING_CONTEXT} tokens of context in use; it slows as context grows)")
    lines.append("Why")
    lines.extend(f"  - {note.message}" for note in r.notes)
    return "\n".join(lines)


def format_installed(models: list[InstalledModel]) -> str:
    if not models:
        return "No models installed. Try: meitapo models pull --plan"
    rows = [("ID", "QUANT", "SIZE", "SOURCE", "PATH")]
    for m in sorted(models, key=lambda m: (m.id, m.quant)):
        size = int(m.spec.file_size_gb[m.quant] * 1e9)
        rows.append((m.id, m.quant, gb(size), m.source, str(m.path)))
    widths = [max(len(row[i]) for row in rows) for i in range(4)]
    return "\n".join(
        "  ".join([*(cell.ljust(w) for cell, w in zip(row[:4], widths, strict=True)), row[4]]) for row in rows
    )


def spec_toml(spec: ModelSpec) -> str:
    """A models.toml entry for this spec (to add a model to the catalog)."""
    lines = ["[[models]]"]
    for key, value in spec.model_dump(exclude_defaults=True).items():
        lines.append(f"{key} = {_toml_value(value)}")
    return "\n".join(lines)


def _toml_value(value: object) -> str:
    if isinstance(value, str):
        return f'"{value}"'
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:.4g}" if value < 1000 else f"{value:.1f}"
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{k} = {_toml_value(v)}" for k, v in value.items()) + " }"
    return str(value)


def format_sampling(spec: ModelSpec) -> str:
    """Which sampling settings the model runs with, and where they came from."""
    if spec.sampling is None:
        return "llama.cpp's defaults (the model's authors publish no settings)"
    source = spec.sampling_from or "catalog"
    where = {"gguf": "the model file", "catalog": "Meitapo's catalog"}.get(source, source.removeprefix("hf:"))
    return f"{spec.sampling.describe()} (from {where})"
