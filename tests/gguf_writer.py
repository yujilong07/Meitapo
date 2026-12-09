"""Write minimal GGUF headers for tests (no tensor data: readers never need it)."""

from __future__ import annotations

import struct
from typing import Any

U32, I32, F32, BOOL, STRING, ARRAY, U64 = 4, 5, 6, 7, 8, 9, 10
_FMT = {U32: "<I", I32: "<i", F32: "<f", BOOL: "<?", U64: "<Q"}


def _string(s: str) -> bytes:
    data = s.encode()
    return struct.pack("<Q", len(data)) + data


def _value(value_type: int, value: Any) -> bytes:
    if value_type == STRING:
        return _string(value)
    if value_type == ARRAY:
        item_type, items = value
        body = b"".join(_value(item_type, item) for item in items)
        return struct.pack("<IQ", item_type, len(items)) + body
    return struct.pack(_FMT[value_type], value)


def _infer(value: Any) -> tuple[int, Any]:
    if isinstance(value, bool):
        return BOOL, value
    if isinstance(value, int):
        return U32, value
    if isinstance(value, float):
        return F32, value
    if isinstance(value, str):
        return STRING, value
    if isinstance(value, list):
        item_type = _infer(value[0])[0] if value else U32
        return ARRAY, (item_type, value)
    raise TypeError(value)


def gguf_bytes(metadata: dict[str, Any], tensors: list[tuple[Any, ...]]) -> bytes:
    """`tensors`: (name, shape) or (name, shape, ggml type); the type is Q4_K when not given."""
    out = [b"GGUF", struct.pack("<IQQ", 3, len(tensors), len(metadata))]
    for key, value in metadata.items():
        value_type, payload = _infer(value)
        out.append(_string(key) + struct.pack("<I", value_type) + _value(value_type, payload))
    for name, shape, *kind in tensors:
        out.append(_string(name) + struct.pack("<I", len(shape)))
        out.append(b"".join(struct.pack("<Q", d) for d in shape))
        out.append(struct.pack("<IQ", kind[0] if kind else 12, 0))  # type, offset 0
    return b"".join(out)


def dense_model(arch: str = "llama", layers: int = 4, hidden: int = 64, **extra: Any) -> bytes:
    """A tiny dense transformer header: attention + FFN tensors in every layer."""
    metadata = {
        "general.architecture": arch,
        "general.name": "Tiny Dense",
        "general.basename": "Tiny",
        f"{arch}.block_count": layers,
        f"{arch}.context_length": 8192,
        f"{arch}.embedding_length": hidden,
        f"{arch}.attention.head_count": 8,
        f"{arch}.attention.head_count_kv": 2,
        "tokenizer.ggml.tokens": [f"tok{i}" for i in range(5000)],  # long: must be skipped
        **extra,
    }
    tensors = [("token_embd.weight", (hidden, 1000))]
    for i in range(layers):
        for t in ("attn_q", "attn_k", "attn_v", "attn_output", "ffn_up", "ffn_down"):
            tensors.append((f"blk.{i}.{t}.weight", (hidden, hidden)))
    return gguf_bytes(metadata, tensors)
