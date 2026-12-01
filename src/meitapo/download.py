"""Resumable, checksum-verified HTTP downloads (models, engine builds)."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

ProgressFn = Callable[[int, int], None]  # (bytes done, bytes total)


class DownloadError(RuntimeError):
    pass


@dataclass(frozen=True)
class RemoteFile:
    path: str  # path inside its repo / release
    size: int
    sha256: str | None

    @property
    def filename(self) -> str:
        return self.path.rsplit("/", 1)[-1]


def download_file(
    client: httpx.Client, url: str, dest: Path, remote: RemoteFile, progress: ProgressFn | None = None
) -> None:
    """Download to `dest`, resuming a previous `.part` file and verifying sha256."""
    if dest.exists() and dest.stat().st_size == remote.size:
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    start = part.stat().st_size if part.exists() else 0
    if start > remote.size:
        part.unlink()
        start = 0
    hasher = hashlib.sha256()
    if start:
        with part.open("rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                hasher.update(block)

    headers = {"Range": f"bytes={start}-"} if start else {}
    with client.stream("GET", url, headers=headers, follow_redirects=True) as response:
        if start and response.status_code == 200:  # server ignored the range: start over
            start, hasher = 0, hashlib.sha256()
        elif response.status_code not in (200, 206):
            raise DownloadError(f"{url}: HTTP {response.status_code}")
        with part.open("ab" if start else "wb") as f:
            done = start
            for block in response.iter_bytes(1 << 20):
                f.write(block)
                hasher.update(block)
                done += len(block)
                if progress:
                    progress(done, remote.size)

    size = part.stat().st_size
    if remote.size and size != remote.size:
        raise DownloadError(f"{dest.name}: got {size} bytes, expected {remote.size}; run again to resume")
    if remote.sha256 and hasher.hexdigest() != remote.sha256:
        part.unlink()
        raise DownloadError(f"{dest.name}: checksum mismatch, the partial file was deleted")
    part.replace(dest)
