from __future__ import annotations

import math

import pytest
from pydantic import ValidationError

from meitapo.catalog import Catalog, ModelSpec
from meitapo.catalog.estimate import active_bytes_per_token, kv_bytes_per_token, weight_bytes


def test_default_catalog_covers_every_role(catalog: Catalog):
    assert len(catalog) > 0
    for role in ("main", "guard", "reviewer"):
        assert catalog.for_role(role), f"no model for role {role}"


def test_reviewers_span_several_families(catalog: Catalog):
    assert len({m.family for m in catalog.for_role("reviewer")}) >= 3


def test_duplicate_ids_rejected():
    spec = dict(id="x", name="X", family="f", roles=["main"], params_b=1, layers=1, kv_heads=1, head_dim=1, context_max=1)
    with pytest.raises(ValueError, match="duplicate"):
        Catalog([ModelSpec(**spec), ModelSpec(**spec)])


@pytest.mark.parametrize(
    "override",
    [
        {"active_params_b": 9.0},  # more active than total
        {"quants": ["Q2_WHATEVER"]},  # unknown format
        {"file_size_gb": {"Q8_0": 1.0}, "quants": ["Q4_K_M"]},  # size for a quant not offered
    ],
)
def test_invalid_specs_rejected(override):
    spec = dict(id="x", name="X", family="f", roles=["main"], params_b=8, layers=32, kv_heads=8, head_dim=128, context_max=8192)
    with pytest.raises(ValidationError):
        ModelSpec(**(spec | override))


def test_weight_size_estimated_from_bits_per_weight(catalog: Catalog):
    # 8.2B params at 4.89 bits ≈ 5.0 GB
    assert weight_bytes(catalog.get("qwen3-8b"), "Q4_K_M") == pytest.approx(5.01e9, rel=0.01)


def test_weight_size_uses_known_file_size(catalog: Catalog):
    assert weight_bytes(catalog.get("gpt-oss-20b"), "MXFP4") == int(12.1e9)


def test_kv_cache_per_token(catalog: Catalog):
    model = catalog.get("qwen3-8b")  # 36 layers, 8 KV heads, 128 dims
    assert kv_bytes_per_token(model, "f16") == 2 * 36 * 8 * 128 * 2
    assert kv_bytes_per_token(model, "q8_0") < kv_bytes_per_token(model, "f16") / 1.8


def test_moe_reads_only_active_weights_and_scores_between_active_and_total(catalog: Catalog):
    moe = catalog.get("qwen3-30b-a3b")
    full = weight_bytes(moe, "Q4_K_M")
    # The header's expert bytes: all else, plus the share of the experts a token uses.
    experts = moe.expert_size_gb["Q4_K_M"] * 1e9
    assert active_bytes_per_token(moe, "Q4_K_M") == int(full - experts + experts * moe.expert_used_share)
    unknown = moe.model_copy(update={"expert_size_gb": {}, "expert_used_share": None})
    assert active_bytes_per_token(unknown, "Q4_K_M") == int(full * 3.3 / 30.5)  # by the share of parameters
    assert moe.score == pytest.approx(math.sqrt(30.5 * 3.3))
    assert moe.active_b < moe.score < moe.params_b
