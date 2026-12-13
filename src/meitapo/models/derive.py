"""Turn GGUF headers into a ModelSpec, so any GGUF model can be planned for.

Everything the planner needs is in the header: layer count, which layers keep
a KV cache, KV heads and head size, context length, and — summed from the
tensor table — total and (for MoE) active parameters.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import PurePath

from meitapo.catalog.spec import ModelSpec, Role, family_of
from meitapo.models.gguf import GgufError, GgufInfo
from meitapo.models.sampling import from_gguf

# "...-Q4_K_M.gguf", "...-UD-Q4_K_XL-00001-of-00003.gguf", "...-MXFP4.gguf", "...-bf16.gguf"
_QUANT_RE = re.compile(
    r"(?:^|[-_.])((?:UD-)?(?:I?Q\d+_[A-Z0-9_]*[A-Z0-9]|BF16|F16|F32|MXFP4(?:_MOE)?))"
    r"(?:-\d{5}-of-\d{5})?\.gguf$",
    re.IGNORECASE,
)
SPLIT_RE = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.IGNORECASE)
# Files that sit next to a model but are not the model: vision projectors,
# speculative-decoding drafts, importance matrices.
AUX_FILE_RE = re.compile(r"^(mmproj|eagle\d*|draft|imatrix)", re.IGNORECASE)
# Tensors whose presence marks a layer that keeps a KV cache.
_KV_TENSORS = {"attn_k", "attn_k_b", "attn_kv_a_mqa"}


def quant_from_filename(filename: str) -> str | None:
    match = _QUANT_RE.search(PurePath(filename).name)
    return match.group(1).upper() if match else None


def model_id_from_filename(filename: str) -> str:
    """'Qwen3-4B-Q4_K_M.gguf' -> 'qwen3-4b'."""
    stem = SPLIT_RE.sub(".gguf", PurePath(filename).name)
    match = _QUANT_RE.search(stem)
    if match:
        stem = stem[: match.start(1)]
    stem = re.sub(r"\.gguf$", "", stem, flags=re.IGNORECASE)
    return re.sub(r"[^a-z0-9.]+", "-", stem.lower()).strip("-.") or "model"


def merge_parts(parts: Sequence[GgufInfo]) -> GgufInfo:
    """A split model keeps metadata in part 1 and spreads tensors over all parts."""
    if not parts:
        raise GgufError("no GGUF parts given")
    tensors = tuple(t for part in parts for t in part.tensors)
    return GgufInfo(version=parts[0].version, metadata=parts[0].metadata, tensors=tensors)


def spec_from_gguf(
    info: GgufInfo,
    *,
    model_id: str,
    quant: str,
    file_size: int,
    roles: tuple[Role, ...] = ("main", "reviewer"),
    gguf_repo: str | None = None,
) -> ModelSpec:
    md = info.metadata
    arch = md.get("general.architecture")
    if not isinstance(arch, str):
        raise GgufError("GGUF has no general.architecture")

    def get(key: str):
        return md.get(f"{arch}.{key}")

    layers = get("block_count")
    if not isinstance(layers, int) or layers <= 0:
        raise GgufError(f"GGUF has no {arch}.block_count")

    heads = _per_layer(get("attention.head_count"), layers)
    kv = get("attention.head_count_kv")
    kv_per_layer = _per_layer(kv, layers) if kv is not None else heads
    attention_kv = [k for k in kv_per_layer if k]
    if not attention_kv:
        raise GgufError("GGUF reports no attention heads")
    kv_heads = max(attention_kv)

    head_dim = _head_dim(get("attention.key_length"), get("attention.value_length"))
    head_dim = head_dim or (get("embedding_length") or 0) // max(heads or [1])
    if head_dim <= 0:
        raise GgufError("cannot determine attention head size")

    kv_layers = _count_kv_layers(info, layers, get("full_attention_interval"), len(attention_kv))
    swa = _sliding_window(info, get, layers, kv_per_layer)
    if swa is not None:
        full_heads, swa_layers, swa_heads = swa
        kv_heads = full_heads or swa_heads
        swa_fields = {
            "swa_layers": swa_layers, "swa_window": get("attention.sliding_window"), "swa_kv_heads": swa_heads,
            "swa_head_dim": _head_dim(get("attention.key_length_swa"), get("attention.value_length_swa")) or head_dim,
        }  # fmt: skip
    else:
        swa_fields = {}

    total = sum(t.elements for t in info.tensors)
    if total <= 0:
        raise GgufError("GGUF has no tensors")
    experts = sum(t.elements for t in info.tensors if "_exps" in t.name)
    expert_count, experts_used = get("expert_count"), get("expert_used_count")
    active = total
    if experts and expert_count and experts_used:
        active = total - experts + experts * experts_used / expert_count

    sizes = [t.size for t in info.tensors]
    expert_size: dict[str, float] = {}
    embedding_size: dict[str, float] = {}
    output_size: dict[str, float] = {}
    if None not in sizes:  # every tensor's size known: exact shares of the file
        whole = sum(s or 0 for s in sizes)

        def share(nbytes: int) -> float:
            return round(file_size * nbytes / whole / 1e9, 6)

        if experts:
            expert_size = {quant: share(sum(t.size or 0 for t in info.tensors if "_exps" in t.name))}
        named = {t.name: t.size or 0 for t in info.tensors}
        if "token_embd.weight" in named:
            # llama.cpp keeps the input embedding in RAM and puts the output matrix on the
            # GPU (a copy of the embedding when the model has no output.weight of its own).
            embedding_size = {quant: share(named["token_embd.weight"])}
            output_size = {quant: share(named.get("output.weight", 0))}

    name = md.get("general.name") or md.get("general.basename") or model_id
    sampling = from_gguf(md)
    return ModelSpec(
        id=model_id,
        name=str(name),
        family=family_of(str(md.get("general.basename") or name)),
        roles=roles,
        params_b=total / 1e9,
        active_params_b=active / 1e9 if active < total else None,
        layers=layers,
        kv_layers=kv_layers if kv_layers < layers else None,
        kv_heads=kv_heads,
        head_dim=head_dim,
        **swa_fields,
        context_max=int(get("context_length") or 4096),
        quants=(quant,),
        file_size_gb={quant: file_size / 1e9},
        expert_size_gb=expert_size,
        embedding_size_gb=embedding_size,
        output_size_gb=output_size,
        expert_used_share=experts_used / expert_count if experts and expert_count and experts_used else None,
        gguf_repo=gguf_repo,
        sampling=sampling,
        sampling_from="gguf" if sampling else None,
    )


def _head_dim(key_len, value_len) -> int | None:
    if key_len and value_len:
        return (key_len + value_len) // 2
    return key_len or None


def _sliding_window(info: GgufInfo, get, layers: int, kv_per_layer: list[int]) -> tuple[int, int, int] | None:
    """(KV heads of the full layers, sliding-window layers, their KV heads), when the
    header says which layers use a window (`attention.sliding_window_pattern`, one
    bool per layer). Headers that give a window but no pattern (llama.cpp knows it per
    architecture) are counted as full layers: an over-estimate, never a guess."""
    pattern, window = get("attention.sliding_window_pattern"), get("attention.sliding_window")
    if not isinstance(pattern, list) or len(pattern) != layers or not isinstance(window, int) or window <= 0:
        return None
    kv_blocks = _kv_blocks(info)
    keeps = [bool(kv_per_layer[i]) and (not kv_blocks or str(i) in kv_blocks) for i in range(layers)]
    full = [kv_per_layer[i] for i in range(layers) if keeps[i] and not pattern[i]]
    windowed = [kv_per_layer[i] for i in range(layers) if keeps[i] and pattern[i]]
    if not windowed:
        return None
    return max(full, default=0), len(windowed), max(windowed)


def _kv_blocks(info: GgufInfo) -> set[str]:
    blocks = set()
    for tensor in info.tensors:
        parts = tensor.name.split(".")
        if len(parts) >= 3 and parts[0] == "blk" and parts[2] in _KV_TENSORS:
            blocks.add(parts[1])
    return blocks


def _per_layer(value, layers: int) -> list[int]:
    """Head counts are either one number or one number per layer."""
    if isinstance(value, list):
        return [int(v) for v in value]
    if isinstance(value, int):
        return [value] * layers
    return []


def _count_kv_layers(info: GgufInfo, layers: int, full_attention_interval, nonzero_kv: int) -> int:
    """Layers that keep a KV cache. Hybrid models interleave attention layers
    with linear-attention / SSM layers that keep only a small fixed state."""
    blocks = _kv_blocks(info)
    if blocks:
        return len(blocks)
    if isinstance(full_attention_interval, int) and full_attention_interval > 0:
        return max(1, layers // full_attention_interval)
    return min(layers, nonzero_kv)
