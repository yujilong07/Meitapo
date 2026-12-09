"""Read the header of a GGUF model file: metadata and the tensor table.

Only the header is read, never the weights, so this works on a local file
or on a remote one through HTTP range requests (a few MB instead of GBs).
Format reference: https://github.com/ggml-org/ggml/blob/master/docs/gguf.md
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from math import prod
from pathlib import Path
from typing import Any, Protocol

import httpx

GGUF_MAGIC = b"GGUF"
# Arrays longer than this (token lists, merges) are skipped and only their
# length is kept; nothing we need is that long.
MAX_KEPT_ARRAY = 4096
CHUNK = 1024 * 1024

_STRING, _ARRAY = 8, 9
_SCALARS = {
    0: "<B", 1: "<b", 2: "<H", 3: "<h", 4: "<I", 5: "<i",
    6: "<f", 7: "<?", 10: "<Q", 11: "<q", 12: "<d",
}  # fmt: skip


class GgufError(ValueError):
    """The data is not a GGUF file we can read."""


class ByteSource(Protocol):
    def read(self, offset: int, size: int) -> bytes:
        """Up to `size` bytes at `offset`; fewer only at end of file."""
        ...


class FileSource:
    def __init__(self, path: Path) -> None:
        self.path = path

    def read(self, offset: int, size: int) -> bytes:
        with self.path.open("rb") as f:
            f.seek(offset)
            return f.read(size)


class HttpSource:
    """Remote file read with HTTP range requests (follows redirects, e.g. to a CDN)."""

    def __init__(self, client: httpx.Client, url: str) -> None:
        self.client = client
        self.url = url

    def read(self, offset: int, size: int) -> bytes:
        headers = {"Range": f"bytes={offset}-{offset + size - 1}"}
        response = self.client.get(self.url, headers=headers, follow_redirects=True)
        if response.status_code == 416:  # range starts past the end
            return b""
        response.raise_for_status()
        if response.status_code != 206:
            raise GgufError(f"server ignored the range request for {self.url}")
        return response.content


class _Cursor:
    """Sequential reader over a ByteSource, fetching CHUNK-sized pieces on demand."""

    def __init__(self, source: ByteSource) -> None:
        self.source = source
        self.pos = 0
        self._buf = b""
        self._buf_start = 0

    def take(self, n: int) -> bytes:
        end = self.pos + n
        while end > self._buf_start + len(self._buf):
            fetch_from = self._buf_start + len(self._buf)
            chunk = self.source.read(fetch_from, max(CHUNK, end - fetch_from))
            if not chunk:
                raise GgufError("unexpected end of file in GGUF header")
            # Drop bytes already consumed so memory stays small.
            keep_from = self.pos - self._buf_start
            self._buf = self._buf[keep_from:] + chunk
            self._buf_start = self.pos
        start = self.pos - self._buf_start
        self.pos = end
        return self._buf[start : start + n]

    def scalar(self, fmt: str) -> Any:
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))[0]

    def string(self) -> str:
        return self.take(self.scalar("<Q")).decode("utf-8", errors="replace")

    def value(self, value_type: int) -> Any:
        if value_type in _SCALARS:
            return self.scalar(_SCALARS[value_type])
        if value_type == _STRING:
            return self.string()
        if value_type == _ARRAY:
            item_type = self.scalar("<I")
            count = self.scalar("<Q")
            if count > MAX_KEPT_ARRAY:
                self._skip_array(item_type, count)
                return SkippedArray(count)
            return [self.value(item_type) for _ in range(count)]
        raise GgufError(f"unknown GGUF value type {value_type}")

    def _skip_array(self, item_type: int, count: int) -> None:
        if item_type in _SCALARS:
            self.take(struct.calcsize(_SCALARS[item_type]) * count)
        elif item_type == _STRING:
            for _ in range(count):
                self.take(self.scalar("<Q"))
        else:
            for _ in range(count):
                self.value(item_type)


@dataclass(frozen=True)
class SkippedArray:
    """Placeholder for a long array we did not keep."""

    length: int


# ggml tensor types: (elements per block, bytes per block), from ggml.h / ggml.c.
# A type missing here (a newer one) makes the tensor's size unknown, never guessed.
TYPE_SIZES: dict[int, tuple[int, int]] = {
    0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 6: (32, 22), 7: (32, 24),  # F32 F16 Q4_0 Q4_1 Q5_0 Q5_1
    8: (32, 34), 9: (32, 36), 10: (256, 84), 11: (256, 110), 12: (256, 144),  # Q8_0 Q8_1 Q2_K Q3_K Q4_K
    13: (256, 176), 14: (256, 210), 15: (256, 292), 16: (256, 66), 17: (256, 74),  # Q5_K Q6_K Q8_K IQ2_XXS IQ2_XS
    18: (256, 98), 19: (256, 50), 20: (32, 18), 21: (256, 110), 22: (256, 82),  # IQ3_XXS IQ1_S IQ4_NL IQ3_S IQ2_S
    23: (256, 136), 24: (1, 1), 25: (1, 2), 26: (1, 4), 27: (1, 8), 28: (1, 8),  # IQ4_XS I8 I16 I32 I64 F64
    29: (256, 56), 30: (1, 2), 34: (256, 54), 35: (256, 66), 39: (32, 17),  # IQ1_M BF16 TQ1_0 TQ2_0 MXFP4
}  # fmt: skip


@dataclass(frozen=True)
class TensorInfo:
    name: str
    shape: tuple[int, ...]
    ggml_type: int
    offset: int = 0  # of its data, from the start of the file's data section

    @property
    def elements(self) -> int:
        return prod(self.shape)

    @property
    def size(self) -> int | None:
        """Bytes of its data; None for a type this table does not know."""
        block = TYPE_SIZES.get(self.ggml_type)
        return None if block is None else self.elements // block[0] * block[1]


@dataclass(frozen=True)
class GgufInfo:
    version: int
    metadata: dict[str, Any]
    tensors: tuple[TensorInfo, ...]


def read_gguf(source: ByteSource) -> GgufInfo:
    cur = _Cursor(source)
    try:
        magic = cur.take(4)
    except GgufError:
        magic = b""
    if magic != GGUF_MAGIC:
        raise GgufError("not a GGUF file")
    version = cur.scalar("<I")
    if version < 2:
        raise GgufError(f"GGUF version {version} is too old")
    tensor_count = cur.scalar("<Q")
    kv_count = cur.scalar("<Q")
    metadata = {}
    for _ in range(kv_count):
        key = cur.string()
        metadata[key] = cur.value(cur.scalar("<I"))
    tensors = []
    for _ in range(tensor_count):
        name = cur.string()
        n_dims = cur.scalar("<I")
        shape = tuple(cur.scalar("<Q") for _ in range(n_dims))
        ggml_type = cur.scalar("<I")
        tensors.append(TensorInfo(name, shape, ggml_type, cur.scalar("<Q")))
    return GgufInfo(version=version, metadata=metadata, tensors=tuple(tensors))


def read_gguf_file(path: Path) -> GgufInfo:
    return read_gguf(FileSource(path))
