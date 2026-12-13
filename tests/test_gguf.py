from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from gguf_writer import dense_model, gguf_bytes

from meitapo.catalog.estimate import active_bytes_per_token, kv_bytes_per_token, kv_cache_bytes
from meitapo.catalog.quant import quant_quality
from meitapo.models import gguf
from meitapo.models.derive import (
    AUX_FILE_RE,
    merge_parts,
    model_id_from_filename,
    quant_from_filename,
    spec_from_gguf,
)
from meitapo.models.gguf import GgufError, HttpSource, SkippedArray, read_gguf, read_gguf_file


class BytesSource:
    def __init__(self, data: bytes) -> None:
        self.data = data

    def read(self, offset: int, size: int) -> bytes:
        return self.data[offset : offset + size]


# --- reader -----------------------------------------------------------------


def test_reads_metadata_and_tensors(tmp_path: Path):
    path = tmp_path / "m.gguf"
    path.write_bytes(dense_model(layers=2))
    info = read_gguf_file(path)
    assert info.version == 3
    assert info.metadata["llama.block_count"] == 2
    assert info.metadata["general.name"] == "Tiny Dense"
    assert info.metadata["tokenizer.ggml.tokens"] == SkippedArray(5000)
    assert info.tensors[0].name == "token_embd.weight"
    assert info.tensors[0].elements == 64 * 1000
    assert len(info.tensors) == 1 + 2 * 6


def test_short_arrays_are_kept():
    data = gguf_bytes({"general.architecture": "x", "x.attention.head_count_kv": [0, 2, 0, 2]}, [])
    assert read_gguf(BytesSource(data)).metadata["x.attention.head_count_kv"] == [0, 2, 0, 2]


def test_tiny_chunks_give_the_same_result(monkeypatch):
    data = dense_model()
    expected = read_gguf(BytesSource(data))
    monkeypatch.setattr(gguf, "CHUNK", 7)  # force a refill every few fields
    assert read_gguf(BytesSource(data)) == expected


@pytest.mark.parametrize("data", [b"NOPE" + b"\0" * 100, dense_model()[:300]])
def test_bad_or_truncated_files_raise(data: bytes):
    with pytest.raises(GgufError):
        read_gguf(BytesSource(data))


def test_http_source_uses_range_requests():
    data = dense_model()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        start, end = request.headers["Range"].removeprefix("bytes=").split("-")
        seen.append((int(start), int(end)))
        return httpx.Response(206, content=data[int(start) : int(end) + 1])

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        info = read_gguf(HttpSource(client, "https://example.test/m.gguf"))
    assert info == read_gguf(BytesSource(data))
    assert seen and seen[0][0] == 0


def test_http_source_rejects_servers_without_range_support():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=dense_model())

    with httpx.Client(transport=httpx.MockTransport(handler)) as client, pytest.raises(GgufError):
        read_gguf(HttpSource(client, "https://example.test/m.gguf"))


# --- deriving a spec ----------------------------------------------------------


def _spec(data: bytes, **kwargs):
    defaults = dict(model_id="m", quant="Q4_K_M", file_size=10**9)
    return spec_from_gguf(read_gguf(BytesSource(data)), **(defaults | kwargs))


def test_dense_model_spec():
    spec = _spec(dense_model(layers=4, hidden=64))
    assert spec.layers == 4
    assert spec.kv_layers is None  # every layer has attention
    assert spec.kv_heads == 2
    assert spec.head_dim == 64 // 8  # embedding / heads when key_length is absent
    assert spec.context_max == 8192
    assert spec.params_b == pytest.approx((64 * 1000 + 4 * 6 * 64 * 64) / 1e9, abs=1e-3)
    assert spec.active_params_b is None
    assert spec.family == "tiny"
    assert spec.file_size_gb == {"Q4_K_M": 1.0}


def test_key_and_value_length_set_head_dim():
    spec = _spec(dense_model(**{"llama.attention.key_length": 192, "llama.attention.value_length": 128}))
    assert spec.head_dim == 160  # average, since K and V are both cached


def test_moe_active_parameters():
    arch = "moe"
    metadata = {
        "general.architecture": arch,
        f"{arch}.block_count": 1,
        f"{arch}.attention.head_count": 4,
        f"{arch}.attention.head_count_kv": 4,
        f"{arch}.attention.key_length": 16,
        f"{arch}.expert_count": 8,
        f"{arch}.expert_used_count": 2,
    }
    tensors = [
        ("blk.0.attn_k.weight", (100, 10)),  # 1,000 always-active params
        ("blk.0.ffn_up_exps.weight", (100, 10, 8)),  # 8,000 expert params, 2/8 active
    ]
    spec = _spec(gguf_bytes(metadata, tensors))
    assert spec.params_b == pytest.approx(9_000 / 1e9)
    assert spec.active_params_b == pytest.approx(3_000 / 1e9)


def test_moe_experts_are_measured_in_bytes():
    """In a mixed file the experts are smaller per weight than the rest (gpt-oss: MXFP4
    experts, 8-bit attention): their share of the bytes, not of the parameters, is what
    a GPU must hold without them."""
    arch = "moe"
    metadata = {
        "general.architecture": arch, f"{arch}.block_count": 1, f"{arch}.attention.head_count": 4,
        f"{arch}.attention.head_count_kv": 4, f"{arch}.attention.key_length": 16,
        f"{arch}.expert_count": 8, f"{arch}.expert_used_count": 2,
    }  # fmt: skip
    f16, mxfp4 = 1, 39
    tensors = [("blk.0.attn_k.weight", (256, 4), f16), ("blk.0.ffn_up_exps.weight", (256, 4, 8), mxfp4)]
    spec = _spec(gguf_bytes(metadata, tensors), file_size=10**9)
    assert spec.expert_size_gb == {"Q4_K_M": pytest.approx(4352 / 6400)}  # 0.68, not 8/9 of the file
    assert spec.expert_used_share == 0.25
    unknown = [("blk.0.attn_k.weight", (256, 4), 99), tensors[1]]  # a type this reader does not know
    assert _spec(gguf_bytes(metadata, unknown)).expert_size_gb == {}  # unknown, not guessed


def test_the_embedding_and_the_output_are_placed_as_llama_cpp_places_them():
    """llama.cpp keeps the input embedding in RAM and puts the output matrix on the GPU
    with any layer, a copy of the embedding when the model has no output of its own: of
    Qwen3.5 9B's 5,417 MiB it holds 4,860 there (545 MiB embedding, 795 output), of Gemma 4
    12B's every tensor (its 787 MiB embedding twice). Read from the tensor table."""
    from meitapo.catalog.estimate import active_bytes_per_token, gpu_weight_bytes, host_weight_bytes, ram_weight_bytes

    arch = "dense"
    metadata = {
        "general.architecture": arch, f"{arch}.block_count": 2, f"{arch}.attention.head_count": 4,
        f"{arch}.attention.head_count_kv": 4, f"{arch}.attention.key_length": 16,
    }  # fmt: skip
    f16 = 1
    layers = [("blk.0.attn_k.weight", (100, 15), f16), ("blk.1.attn_k.weight", (100, 15), f16)]
    own = _spec(gguf_bytes(metadata, [("token_embd.weight", (100, 10), f16), *layers, ("output.weight", (100, 10), f16)]))
    assert (own.embedding_size_gb, own.output_size_gb) == ({"Q4_K_M": 0.2}, {"Q4_K_M": 0.2})  # of 1 GB
    assert gpu_weight_bytes(own, "Q4_K_M", 2) == pytest.approx(0.8e9)  # all but the embedding
    assert gpu_weight_bytes(own, "Q4_K_M", 1) == pytest.approx(0.5e9)  # the output and one layer
    assert host_weight_bytes(own, "Q4_K_M", 1) == pytest.approx(0.5e9)  # the embedding and one layer
    assert ram_weight_bytes(own, "Q4_K_M", 1) == pytest.approx(0.3e9)  # what a prompt copies: the layer
    assert active_bytes_per_token(own, "Q4_K_M") == pytest.approx(0.8e9)  # one row of the embedding
    tied = _spec(gguf_bytes(metadata, [("token_embd.weight", (100, 10), f16), *layers]))
    assert tied.output_size_gb == {"Q4_K_M": 0.0}
    assert gpu_weight_bytes(tied, "Q4_K_M", 2) == pytest.approx(1e9)  # every byte, the embedding as output
    assert host_weight_bytes(tied, "Q4_K_M", 2) == pytest.approx(0.25e9)
    assert active_bytes_per_token(tied, "Q4_K_M") == pytest.approx(1e9)  # read as the output
    assert gpu_weight_bytes(tied, "Q4_K_M", 0) == 0 and host_weight_bytes(tied, "Q4_K_M", 0) == pytest.approx(1e9)


def test_hybrid_model_counts_only_attention_layers():
    arch = "hybrid"
    metadata = {
        "general.architecture": arch,
        f"{arch}.block_count": 8,
        f"{arch}.attention.head_count": 4,
        f"{arch}.attention.head_count_kv": 2,
        f"{arch}.attention.key_length": 64,
    }
    tensors = []
    for i in range(8):
        kind = "attn_k" if i % 4 == 3 else "ssm_out"  # every 4th layer is full attention
        tensors.append((f"blk.{i}.{kind}.weight", (64, 64)))
    spec = _spec(gguf_bytes(metadata, tensors))
    assert spec.kv_layers == 2
    assert kv_bytes_per_token(spec, "f16") == 2 * 2 * 2 * 64 * 2


def _windowed(pattern: list[bool] | None, window: int = 1024) -> bytes:
    """A Gemma 4-like header: 5 of every 6 layers attend over a window, with 8 KV heads
    of 256; the others over everything, with 1 KV head of 512 (as published)."""
    arch, layers = "gemma4", 12
    metadata = {
        "general.architecture": arch,
        f"{arch}.block_count": layers,
        f"{arch}.attention.head_count": 16,
        f"{arch}.attention.head_count_kv": [1 if i % 6 == 5 else 8 for i in range(layers)],
        f"{arch}.attention.key_length": 512,
        f"{arch}.attention.value_length": 512,
        f"{arch}.attention.key_length_swa": 256,
        f"{arch}.attention.value_length_swa": 256,
        f"{arch}.attention.sliding_window": window,
    }
    if pattern is not None:
        metadata[f"{arch}.attention.sliding_window_pattern"] = pattern
    return gguf_bytes(metadata, [(f"blk.{i}.attn_k.weight", (64, 64)) for i in range(layers)])


def test_sliding_window_layers_keep_only_their_window():
    spec = _spec(_windowed([i % 6 != 5 for i in range(12)]))
    assert (spec.swa_layers, spec.swa_window, spec.swa_kv_heads, spec.swa_head_dim) == (10, 1024, 8, 256)
    assert (spec.full_attention_layers, spec.kv_heads, spec.head_dim) == (2, 1, 512)
    full, windowed = 2 * 2 * 1 * 512, 2 * 10 * 8 * 256  # K and V elements per token
    # llama.cpp keeps the window and one batch (512) for windowed layers: measured on
    # Gemma 4 12B at 32K, 272 + 255 MiB where every layer at full length would be 13 GiB.
    assert kv_cache_bytes(spec, "f16", 32768) == (full * 32768 + windowed * 1536) * 2
    assert kv_cache_bytes(spec, "f16", 1000) == (full + windowed) * 1000 * 2  # shorter than a window
    assert kv_bytes_per_token(spec, "f16") == (full + windowed) * 2


def test_a_window_without_its_pattern_counts_every_layer_in_full():
    # llama.cpp knows some patterns per architecture; the header does not say them.
    spec = _spec(_windowed(None))
    assert spec.swa_layers == 0
    assert kv_cache_bytes(spec, "f16", 32768) == 2 * 12 * 8 * 512 * 2 * 32768  # the most each layer could need


def test_full_attention_interval_when_tensors_do_not_tell():
    arch = "hy"
    metadata = {
        "general.architecture": arch,
        f"{arch}.block_count": 12,
        f"{arch}.attention.head_count": 4,
        f"{arch}.attention.key_length": 32,
        f"{arch}.full_attention_interval": 4,
    }
    spec = _spec(gguf_bytes(metadata, [("blk.0.attn_qkv.weight", (8, 8))]))
    assert spec.kv_layers == 3


def test_per_layer_kv_heads_with_zeros():
    arch = "pl"
    metadata = {
        "general.architecture": arch,
        f"{arch}.block_count": 4,
        f"{arch}.attention.head_count": [8, 8, 8, 8],
        f"{arch}.attention.head_count_kv": [0, 4, 0, 2],
        f"{arch}.attention.key_length": 32,
    }
    spec = _spec(gguf_bytes(metadata, [("blk.0.ffn_up.weight", (8, 8))]))
    assert spec.kv_heads == 4
    assert spec.kv_layers == 2


def test_split_parts_merge_tensor_tables():
    first = read_gguf(BytesSource(dense_model(layers=2)))
    second = read_gguf(BytesSource(gguf_bytes({}, [("blk.1.ffn_gate.weight", (10, 10))])))
    merged = merge_parts([first, second])
    assert merged.metadata is first.metadata
    assert len(merged.tensors) == len(first.tensors) + 1


def test_missing_architecture_raises():
    with pytest.raises(GgufError):
        _spec(gguf_bytes({"general.name": "x"}, [("a", (1,))]))


def test_derived_spec_estimates_from_real_file_size():
    spec = _spec(dense_model(), quant="UD-Q4_K_XL", file_size=2 * 10**9)
    assert spec.quants == ("UD-Q4_K_XL",)
    assert active_bytes_per_token(spec, "UD-Q4_K_XL") == 2 * 10**9


# --- file names -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "quant", "model_id"),
    [
        ("Qwen3-4B-Q4_K_M.gguf", "Q4_K_M", "qwen3-4b"),
        ("Qwen3.6-35B-A3B-UD-Q4_K_XL.gguf", "UD-Q4_K_XL", "qwen3.6-35b-a3b"),
        ("Qwen3-235B-A22B-Q4_K_M-00001-of-00005.gguf", "Q4_K_M", "qwen3-235b-a22b"),
        ("gpt-oss-20b-MXFP4.gguf", "MXFP4", "gpt-oss-20b"),
        ("phi-4-IQ4_XS.gguf", "IQ4_XS", "phi-4"),
        ("Qwen3-0.6B-Q8_0.gguf", "Q8_0", "qwen3-0.6b"),
        ("some-model-bf16.gguf", "BF16", "some-model"),
        ("weird.gguf", None, "weird"),
    ],
)
def test_file_names(filename: str, quant: str | None, model_id: str):
    assert quant_from_filename(filename) == quant
    assert model_id_from_filename(filename) == model_id


def test_auxiliary_files_are_recognised():
    assert AUX_FILE_RE.match("mmproj-Qwen3-VL-8B-F16.gguf")
    assert AUX_FILE_RE.match("eagle3-gpt-oss-20b-Q8_0.gguf")
    assert not AUX_FILE_RE.match("gpt-oss-20b-MXFP4.gguf")


def test_quant_quality_interpolates_unknown_formats():
    assert quant_quality("Q4_K_M", 4.0) == 0.96  # known formats ignore bits
    assert quant_quality("IQ4_XS", 4.3) == pytest.approx(0.924, abs=0.01)
    assert quant_quality("IQ1_S", 1.6) == 0.75
    assert quant_quality("BF16", 16.0) == 1.0
    bits = [2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 9.0]
    qualities = [quant_quality("X", b) for b in bits]
    assert qualities == sorted(qualities)
