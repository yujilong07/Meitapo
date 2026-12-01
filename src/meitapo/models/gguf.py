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


@dataclass(frozen=True)
class TensorInfo:
    name: str
    shape: tuple[int, ...]
    ggml_type: int

    @property
    def elements(self) -> int:
        return prod(self.shape)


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
        cur.scalar("<Q")  # data offset, not needed
        tensors.append(TensorInfo(name, shape, ggml_type))
    return GgufInfo(version=version, metadata=metadata, tensors=tuple(tensors))


def read_gguf_file(path: Path) -> GgufInfo:
    return read_gguf(FileSource(path))
