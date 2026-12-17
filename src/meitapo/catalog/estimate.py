"""Memory and bandwidth cost of running a model.

All results are estimates with deliberate headroom; a benchmark of the real
engine replaces the speed side of them (see meitapo.engines.bench).
"""

from __future__ import annotations

from meitapo.catalog.quant import KV_BYTES_PER_ELEMENT, QUANT_BITS_PER_WEIGHT, quant_quality
from meitapo.catalog.spec import ModelSpec
from meitapo.hardware.types import MiB

# Scratch buffers the engine allocates on each device it uses.
BASE_COMPUTE_BYTES = 256 * MiB
COMPUTE_SHARE_OF_WEIGHTS = 0.04
# Host-side memory a fully offloaded model still needs.
HOST_OVERHEAD_BYTES = 256 * MiB
# A sliding-window layer's cache holds its window plus one batch of new tokens
# (llama.cpp: n_swa + n_ubatch cells; 512 is its default --ubatch-size, which Meitapo keeps).
SWA_BATCH_TOKENS = 512


def weight_bytes(model: ModelSpec, quant: str) -> int:
    if quant in model.file_size_gb:
        return int(model.file_size_gb[quant] * 1e9)
    return int(model.params_b * 1e9 * QUANT_BITS_PER_WEIGHT[quant] / 8)


def bits_per_weight(model: ModelSpec, quant: str) -> float:
    return weight_bytes(model, quant) * 8 / (model.params_b * 1e9)


def model_quant_quality(model: ModelSpec, quant: str) -> float:
    return quant_quality(quant, bits_per_weight(model, quant))


def expert_bytes(model: ModelSpec, quant: str) -> int | None:
    """The expert weights' bytes in this quant's file (MoE, read from a header); None when
    not known: the model is then only split by whole layers."""
    if quant not in model.expert_size_gb or model.expert_used_share is None:
        return None
    return int(model.expert_size_gb[quant] * 1e9)


def active_bytes_per_token(model: ModelSpec, quant: str) -> int:
    """Weight bytes read to generate one token. MoE models read only the active experts:
    from the file's own expert bytes when known (exact in a mixed file, where the experts
    are smaller per weight than the rest), else by the share of active parameters. A token
    reads one row of the input embedding, so a model with an output matrix of its own does
    not read the embedding's bytes (Qwen3.5 9B: 545 MiB of 5,417); one that reuses it as
    the output reads them there."""
    weights, experts = weight_bytes(model, quant), expert_bytes(model, quant)
    if model.output_size_gb.get(quant, 0.0) > 0:
        weights -= int(model.embedding_size_gb.get(quant, 0.0) * 1e9)
    if experts is not None and model.expert_used_share is not None:
        return int(weights - experts + experts * model.expert_used_share)
    return int(weights * model.active_b / model.params_b)


def gpu_read_share(model: ModelSpec, quant: str, gpu_layers: int, cpu_expert_layers: int = 0) -> float:
    """Share of the weight bytes a token reads that lie on the GPU: its layers' share, less
    the active experts of the `cpu_expert_layers` layers whose experts stay in RAM (MoE)."""
    share = gpu_layers / model.layers
    experts = expert_bytes(model, quant)
    if cpu_expert_layers and experts is not None and model.expert_used_share is not None:
        read_in_ram = cpu_expert_layers * experts / model.layers * model.expert_used_share
        share -= read_in_ram / active_bytes_per_token(model, quant)
    return share


def _layout(model: ModelSpec, quant: str) -> tuple[int, int, int] | None:
    """(input embedding, output matrix the GPU holds, the repeating layers) in bytes, from
    the file's tensor table; None when the header did not tell."""
    embedding = int(model.embedding_size_gb.get(quant, 0.0) * 1e9)
    if embedding <= 0:
        return None
    own_output = int(model.output_size_gb.get(quant, 0.0) * 1e9)
    return embedding, own_output or embedding, weight_bytes(model, quant) - embedding - own_output


def layer_parts(model: ModelSpec, quant: str) -> tuple[int, int]:
    """(the output matrix the GPU holds with any layer, all repeating layers' bytes); with
    no layout from the header the whole file counts as layers."""
    layout = _layout(model, quant)
    return (layout[1], layout[2]) if layout is not None else (0, weight_bytes(model, quant))


def gpu_weight_bytes(model: ModelSpec, quant: str, gpu_layers: int, cpu_expert_layers: int = 0) -> int:
    """Weight bytes on the GPU with `gpu_layers` of the repeating layers there. llama.cpp
    keeps the input embedding in RAM and puts the output matrix on the GPU with any layer
    (a model whose output reuses the embedding gets a copy): Qwen3.5 9B whole holds 4,861
    MiB of its 5,417 there, Gemma 4 12B all 6,637 of its tensors."""
    if gpu_layers <= 0:
        return 0
    layout = _layout(model, quant)
    if layout is None:
        on_gpu = weight_bytes(model, quant) * gpu_layers / model.layers
    else:
        _, output, layers = layout
        on_gpu = output + layers * gpu_layers / model.layers
    experts = expert_bytes(model, quant)
    if cpu_expert_layers and experts is not None:
        on_gpu -= experts * cpu_expert_layers / model.layers
    return int(on_gpu)


def host_weight_bytes(model: ModelSpec, quant: str, gpu_layers: int, cpu_expert_layers: int = 0) -> int:
    """Weight bytes in RAM: all of them with no layer on the GPU, else the input embedding,
    the layers off the GPU and the experts kept in RAM."""
    weights = weight_bytes(model, quant)
    layout = _layout(model, quant)
    if gpu_layers <= 0 or layout is None:
        return weights - gpu_weight_bytes(model, quant, gpu_layers, cpu_expert_layers)
    embedding, _, _ = layout
    return embedding + ram_weight_bytes(model, quant, gpu_layers, cpu_expert_layers)


def ram_weight_bytes(model: ModelSpec, quant: str, gpu_layers: int, cpu_expert_layers: int = 0) -> int:
    """Weight bytes of the layers kept in RAM: the repeating layers off the GPU and the
    experts of the `cpu_expert_layers` layers whose experts stay in RAM (MoE). A prompt's
    batches copy them to the GPU, whose speed reads it (llama.cpp's op offload); the input
    embedding is not copied (a token reads one row of it)."""
    layout = _layout(model, quant)
    layers = layout[2] if layout is not None else weight_bytes(model, quant)
    kept = layers * (model.layers - gpu_layers) / model.layers
    experts = expert_bytes(model, quant)
    if cpu_expert_layers and experts is not None:
        kept += experts * cpu_expert_layers / model.layers
    return int(kept)


def _kv_widths(model: ModelSpec) -> tuple[int, int]:
    """K and V elements one token adds to (full layers, sliding-window layers)."""
    full = 2 * model.full_attention_layers * model.kv_heads * model.head_dim
    swa = 2 * model.swa_layers * (model.swa_kv_heads or model.kv_heads) * (model.swa_head_dim or model.head_dim)
    return full, swa


def kv_bytes_per_token(model: ModelSpec, kv_type: str) -> float:
    """What one token of context adds to the KV cache while it fits every layer's
    window (all layers grow); past a window only the full layers do (`kv_cache_bytes`)."""
    return sum(_kv_widths(model)) * KV_BYTES_PER_ELEMENT[kv_type]


def kv_cache_bytes(model: ModelSpec, kv_type: str, context: int) -> int:
    """The KV cache for a context: full layers keep every token, sliding-window
    layers their window and one batch."""
    full, swa = _kv_widths(model)
    window = min(context, (model.swa_window or 0) + SWA_BATCH_TOKENS)
    return int((full * context + swa * window) * KV_BYTES_PER_ELEMENT[kv_type])


def kv_read_bytes(model: ModelSpec, context: int) -> float:
    """KV-cache work to generate one token at this context, for speed estimates:
    sliding-window layers read their window only. Counted at f16 whatever the cache
    type: attention is largely compute-bound, so a quantised cache saves memory but not
    time (on a CPU q8_0 was measured slightly slower than f16)."""
    full, swa = _kv_widths(model)
    return (full * context + swa * min(context, model.swa_window or context)) * KV_BYTES_PER_ELEMENT["f16"]


def compute_overhead_bytes(model: ModelSpec, quant: str) -> int:
    return BASE_COMPUTE_BYTES + int(COMPUTE_SHARE_OF_WEIGHTS * weight_bytes(model, quant))
