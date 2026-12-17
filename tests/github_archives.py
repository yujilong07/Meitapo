"""Archives the GitHub CLI tests build in memory, shaped like the release's (no network)."""

from __future__ import annotations

import hashlib
import io
import tarfile
import zipfile

import httpx

from meitapo.github import install


def tar_gz(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tarred:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755
            tarred.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def zip_of(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zipped:
        for name, data in members.items():
            zipped.writestr(name, data)
    return buffer.getvalue()


def asset_for(name: str, data: bytes, os_name: str, arch: str = "amd64") -> install.Asset:
    return install.Asset(os=os_name, arch=arch, name=name, sha256=hashlib.sha256(data).hexdigest())


def serving(data: bytes | None, status: int = 200) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if data is None or status != 200:
            return httpx.Response(status)
        return httpx.Response(200, content=data)

    return httpx.Client(transport=httpx.MockTransport(handler))


LINUX = tar_gz({
    "gh_2.107.0_linux_amd64/bin/gh": b"#!fake gh",
    "gh_2.107.0_linux_amd64/LICENSE": b"MIT",
    "gh_2.107.0_linux_amd64/share/man/man1/gh.1": b".TH gh",
})  # fmt: skip
WINDOWS = zip_of({"bin/gh.exe": b"MZ fake gh", "LICENSE": b"MIT"})
