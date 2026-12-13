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
    are smaller per weight than the rest), else by the share of active parameters."""
    weights, experts = weight_bytes(model, quant), expert_bytes(model, quant)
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


def ram_weight_bytes(model: ModelSpec, quant: str, gpu_layers: int, cpu_expert_layers: int = 0) -> int:
    """Weight bytes kept in RAM: the layers off the GPU, and the experts of the
    `cpu_expert_layers` layers whose experts stay in RAM (MoE). A prompt's batches copy
    them to the GPU, whose speed reads it (llama.cpp's op offload)."""
    weights = weight_bytes(model, quant)
    kept = weights * (model.layers - gpu_layers) / model.layers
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
