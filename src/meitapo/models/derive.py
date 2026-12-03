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

    key_len, value_len = get("attention.key_length"), get("attention.value_length")
    if key_len and value_len:
        head_dim = (key_len + value_len) // 2
    elif key_len:
        head_dim = key_len
    else:
        head_dim = (get("embedding_length") or 0) // max(heads or [1])
    if head_dim <= 0:
        raise GgufError("cannot determine attention head size")

    kv_layers = _count_kv_layers(info, layers, get("full_attention_interval"), len(attention_kv))

    total = sum(t.elements for t in info.tensors)
    if total <= 0:
        raise GgufError("GGUF has no tensors")
    experts = sum(t.elements for t in info.tensors if "_exps" in t.name)
    expert_count, experts_used = get("expert_count"), get("expert_used_count")
    active = total
    if experts and expert_count and experts_used:
        active = total - experts + experts * experts_used / expert_count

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
        context_max=int(get("context_length") or 4096),
        quants=(quant,),
        file_size_gb={quant: file_size / 1e9},
        gguf_repo=gguf_repo,
        sampling=sampling,
        sampling_from="gguf" if sampling else None,
    )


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
    blocks = set()
    for tensor in info.tensors:
        parts = tensor.name.split(".")
        if len(parts) >= 3 and parts[0] == "blk" and parts[2] in _KV_TENSORS:
            blocks.add(parts[1])
    if blocks:
        return len(blocks)
    if isinstance(full_attention_interval, int) and full_attention_interval > 0:
        return max(1, layers // full_attention_interval)
    return min(layers, nonzero_kv)
