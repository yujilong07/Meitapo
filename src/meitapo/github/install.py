"""Installing the GitHub CLI (gh) when the system has none (decision 89).

The release is pinned in catalog/github.toml with the sha256 of each archive. The archive is
downloaded from the official release, checked against that sha256, and only its `bin/gh`
program is taken from it: nothing else in the archive is written, no package manager runs,
no root is needed. The program goes into Meitapo's own folder, for this version only.
gh keeps the GitHub login itself; nothing here reads or writes it.
"""

from __future__ import annotations

import platform
import shutil
import sys
import tarfile
import tomllib
import zipfile
from functools import cache
from importlib import resources
from pathlib import Path, PurePosixPath

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.download import DownloadError, RemoteFile, download_file
from meitapo.errors import Refusal
from meitapo.paths import data_dir


class Asset(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    os: str  # linux, macos, windows
    arch: str  # amd64, arm64
    name: str  # the archive's file name in the release
    sha256: str


class Pinned(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    source: str  # the release downloads page
    assets: tuple[Asset, ...]


@cache
def pinned() -> Pinned:
    text = resources.files("meitapo.catalog").joinpath("github.toml").read_text(encoding="utf-8")
    data = tomllib.loads(text)
    return Pinned(
        version=data["version"], source=data["source"],
        assets=tuple(Asset.model_validate(entry) for entry in data.get("asset", [])),
    )  # fmt: skip


def current_platform() -> tuple[str, str]:
    """This machine as the table names it: (os, arch). Unknown machines keep their own names
    and match no asset."""
    system = {"linux": "linux", "darwin": "macos", "win32": "windows"}.get(sys.platform, sys.platform)
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)
    return system, arch


def select_asset(os_name: str, arch: str) -> Asset | None:
    return next((a for a in pinned().assets if a.os == os_name and a.arch == arch), None)


def asset_url(asset: Asset) -> str:
    return f"{pinned().source}/v{pinned().version}/{asset.name}"


def install_root() -> Path:
    """The folder of this version's program: `bin/gh` (or `bin/gh.exe`) inside it."""
    return data_dir() / "tools" / f"gh-{pinned().version}"


def program_name(os_name: str) -> str:
    return "gh.exe" if os_name == "windows" else "gh"


def installed_program(root: Path, os_name: str) -> Path | None:
    path = root / "bin" / program_name(os_name)
    return path if path.is_file() else None


def install(client: httpx.Client, asset: Asset, root: Path) -> Path:
    """Download the pinned archive, check it, and put its program at `root`/bin. Returns the
    program's path. Raises Refusal: `github.download_failed`, `github.no_program`,
    `github.bad_archive`. A partial download is not resumed: the archive is small, and a
    partial file is deleted first so a resume cannot skip the checksum."""
    archive = root.parent / asset.name
    try:
        archive.parent.mkdir(parents=True, exist_ok=True)
        archive.unlink(missing_ok=True)
        archive.with_name(archive.name + ".part").unlink(missing_ok=True)
    except OSError as exc:
        raise Refusal(f"the GitHub CLI folder cannot be written: {exc}", "github.install_failed", detail=exc) from exc
    try:
        # size 0: the release does not list it here; the checksum is what is checked
        download_file(client, asset_url(asset), archive, RemoteFile(asset.name, 0, asset.sha256))
    except (DownloadError, httpx.HTTPError) as exc:
        raise Refusal(f"the GitHub CLI could not be downloaded: {exc}", "github.download_failed", detail=exc) from exc
    except OSError as exc:
        raise Refusal(f"the GitHub CLI could not be saved: {exc}", "github.install_failed", detail=exc) from exc
    program = root / "bin" / program_name(asset.os)
    staging = program.with_name(program.name + ".part")
    try:
        program.parent.mkdir(parents=True, exist_ok=True)
        _copy_program(archive, staging, program_name(asset.os))
        if asset.os != "windows":
            staging.chmod(0o755)
        staging.replace(program)
    except (zipfile.BadZipFile, tarfile.TarError) as exc:
        raise Refusal(f"the GitHub CLI archive could not be read: {exc}", "github.bad_archive") from exc
    except OSError as exc:
        raise Refusal(f"the GitHub CLI could not be installed: {exc}", "github.install_failed", detail=exc) from exc
    finally:
        archive.unlink(missing_ok=True)
        staging.unlink(missing_ok=True)  # left only when copying failed; a finished one was moved
    return program


def _copy_program(archive: Path, dest: Path, wanted: str) -> None:
    """Copy the one `bin/<wanted>` member of the archive to `dest`. No other member is written."""
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zipped:
            found = [m for m in zipped.infolist() if not m.is_dir() and _is_program(m.filename, wanted)]
            if len(found) != 1:
                raise Refusal(f"the archive holds {len(found)} programs named {wanted}", "github.no_program")
            with zipped.open(found[0]) as source, dest.open("wb") as out:
                shutil.copyfileobj(source, out)
        return
    with tarfile.open(archive, "r:gz") as tarred:
        tar_found = [m for m in tarred.getmembers() if m.isfile() and _is_program(m.name, wanted)]
        if len(tar_found) != 1:
            raise Refusal(f"the archive holds {len(tar_found)} programs named {wanted}", "github.no_program")
        source_file = tarred.extractfile(tar_found[0])
        if source_file is None:
            raise Refusal(f"the archive's {wanted} cannot be read", "github.no_program")
        with source_file, dest.open("wb") as out:
            shutil.copyfileobj(source_file, out)


def _is_program(name: str, wanted: str) -> bool:
    """`<folder>/bin/<wanted>` at the archive's top; never an absolute or `..` path."""
    parts = PurePosixPath(name).parts
    return not name.startswith("/") and ".." not in parts and parts[-2:] == ("bin", wanted)
