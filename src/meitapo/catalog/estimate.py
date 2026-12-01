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


def weight_bytes(model: ModelSpec, quant: str) -> int:
    if quant in model.file_size_gb:
        return int(model.file_size_gb[quant] * 1e9)
    return int(model.params_b * 1e9 * QUANT_BITS_PER_WEIGHT[quant] / 8)


def bits_per_weight(model: ModelSpec, quant: str) -> float:
    return weight_bytes(model, quant) * 8 / (model.params_b * 1e9)


def model_quant_quality(model: ModelSpec, quant: str) -> float:
    return quant_quality(quant, bits_per_weight(model, quant))


def active_bytes_per_token(model: ModelSpec, quant: str) -> int:
    """Weight bytes read to generate one token. MoE models read only the active experts."""
    return int(weight_bytes(model, quant) * model.active_b / model.params_b)


def kv_bytes_per_token(model: ModelSpec, kv_type: str) -> float:
    """K and V vectors for every attention layer and KV head. Sliding-window
    layers need less than this; we over-estimate them on purpose."""
    return 2 * model.attention_layers * model.kv_heads * model.head_dim * KV_BYTES_PER_ELEMENT[kv_type]


def kv_cost_bytes_per_token(model: ModelSpec) -> float:
    """KV-cache work per generated token, per token of context, for speed
    estimates. Counted at f16 whatever the cache type: attention is largely
    compute-bound, so a quantised cache saves memory but not time (on a CPU
    q8_0 was measured slightly slower than f16)."""
    return kv_bytes_per_token(model, "f16")


def compute_overhead_bytes(model: ModelSpec, quant: str) -> int:
    return BASE_COMPUTE_BYTES + int(COMPUTE_SHARE_OF_WEIGHTS * weight_bytes(model, quant))
