"""The GitHub CLI's pinned release: the table, the archive of this platform, and the install
that takes only the gh program from a checksum-verified archive (no network: MockTransport)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from github_archives import LINUX, WINDOWS, asset_for, serving, tar_gz
from meitapo.errors import Refusal
from meitapo.github import install

PLATFORMS = {
    ("linux", "amd64"): "gh_2.107.0_linux_amd64.tar.gz",
    ("linux", "arm64"): "gh_2.107.0_linux_arm64.tar.gz",
    ("macos", "amd64"): "gh_2.107.0_macOS_amd64.zip",
    ("macos", "arm64"): "gh_2.107.0_macOS_arm64.zip",
    ("windows", "amd64"): "gh_2.107.0_windows_amd64.zip",
    ("windows", "arm64"): "gh_2.107.0_windows_arm64.zip",
}


def test_the_pinned_release_has_every_platform_with_its_checksum():
    pinned = install.pinned()
    assert pinned.version == "2.107.0"
    assert {(a.os, a.arch): a.name for a in pinned.assets} == PLATFORMS
    for asset in pinned.assets:
        assert len(asset.sha256) == 64 and set(asset.sha256) <= set("0123456789abcdef")
        assert asset.name.startswith("gh_2.107.0_")
        assert install.asset_url(asset) == f"https://github.com/cli/cli/releases/download/v2.107.0/{asset.name}"


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("linux", "x86_64", ("linux", "amd64")),
        ("linux", "aarch64", ("linux", "arm64")),
        ("darwin", "arm64", ("macos", "arm64")),
        ("darwin", "x86_64", ("macos", "amd64")),
        ("win32", "AMD64", ("windows", "amd64")),
        ("freebsd", "riscv64", ("freebsd", "riscv64")),
    ],
)
def test_this_machine_is_named_as_the_table_names_it(monkeypatch, system: str, machine: str, expected):
    monkeypatch.setattr(install.sys, "platform", system)
    monkeypatch.setattr(install.platform, "machine", lambda: machine)
    assert install.current_platform() == expected


def test_a_platform_without_a_release_has_no_asset():
    assert install.select_asset("freebsd", "riscv64") is None
    assert install.select_asset("linux", "arm64").name == "gh_2.107.0_linux_arm64.tar.gz"


def test_the_program_is_taken_from_the_archive_and_nothing_else_is_written(tmp_path: Path):
    root = tmp_path / "tools" / "gh-2.107.0"
    with serving(LINUX) as client:
        program = install.install(client, asset_for("gh_2.107.0_linux_amd64.tar.gz", LINUX, "linux"), root)
    assert program == root / "bin" / "gh"
    assert program.read_bytes() == b"#!fake gh"
    if os.name != "nt":
        assert program.stat().st_mode & 0o777 == 0o755
    assert sorted(p.relative_to(root).as_posix() for p in root.rglob("*")) == ["bin", "bin/gh"]
    assert list((tmp_path / "tools").iterdir()) == [root]  # the archive is gone


def test_a_windows_archive_gives_gh_exe(tmp_path: Path):
    root = tmp_path / "tools" / "gh-2.107.0"
    with serving(WINDOWS) as client:
        program = install.install(client, asset_for("gh_2.107.0_windows_amd64.zip", WINDOWS, "windows"), root)
    assert program == root / "bin" / "gh.exe"
    assert install.installed_program(root, "windows") == program
    assert install.installed_program(root, "linux") is None


def test_a_checksum_that_does_not_match_installs_nothing(tmp_path: Path):
    root = tmp_path / "tools" / "gh-2.107.0"
    wrong = install.Asset(os="linux", arch="amd64", name="gh_2.107.0_linux_amd64.tar.gz", sha256="0" * 64)
    with serving(LINUX) as client, pytest.raises(Refusal) as refused:
        install.install(client, wrong, root)
    assert refused.value.code == "github.download_failed"
    assert not (root / "bin" / "gh").exists()
    assert list((tmp_path / "tools").iterdir()) == []


def test_a_failed_download_is_refused_with_its_status(tmp_path: Path):
    asset = asset_for("gh_2.107.0_linux_amd64.tar.gz", LINUX, "linux")
    with serving(None, status=503) as client, pytest.raises(Refusal) as refused:
        install.install(client, asset, tmp_path / "tools" / "gh-2.107.0")
    assert refused.value.code == "github.download_failed"
    assert "503" in refused.value.params["detail"]


def test_an_archive_without_the_program_is_refused_and_leaves_no_partial_file(tmp_path: Path):
    data = tar_gz({"gh_2.107.0_linux_amd64/LICENSE": b"MIT"})
    root = tmp_path / "tools" / "gh-2.107.0"
    with serving(data) as client, pytest.raises(Refusal) as refused:
        install.install(client, asset_for("gh_2.107.0_linux_amd64.tar.gz", data, "linux"), root)
    assert refused.value.code == "github.no_program"
    assert install.installed_program(root, "linux") is None
    assert not any(root.rglob("*.part"))


@pytest.mark.parametrize(
    "members",
    [
        {"../bin/gh": b"outside", "gh_2.107.0/LICENSE": b"MIT"},  # a path that climbs out of the archive
        {"a/bin/gh": b"one", "b/bin/gh": b"two"},  # two programs: which one is gh is not known
    ],
)
def test_an_archive_whose_program_is_not_certain_is_refused(tmp_path: Path, members: dict[str, bytes]):
    data = tar_gz(members)
    root = tmp_path / "tools" / "gh-2.107.0"
    with serving(data) as client, pytest.raises(Refusal) as refused:
        install.install(client, asset_for("gh_2.107.0_linux_amd64.tar.gz", data, "linux"), root)
    assert refused.value.code == "github.no_program"
    assert install.installed_program(root, "linux") is None
    assert not (tmp_path / "tools" / "bin").exists()  # nothing written where "../bin/gh" points


def test_a_file_that_is_not_an_archive_is_refused_as_a_bad_archive(tmp_path: Path):
    data = b"this is not an archive"
    root = tmp_path / "tools" / "gh-2.107.0"
    with serving(data) as client, pytest.raises(Refusal) as refused:
        install.install(client, asset_for("gh_2.107.0_linux_amd64.tar.gz", data, "linux"), root)
    assert refused.value.code == "github.bad_archive"
    assert install.installed_program(root, "linux") is None
    assert not any(path.is_file() for path in (tmp_path / "tools").rglob("*"))  # neither archive nor program


def test_a_folder_that_cannot_be_written_is_an_install_refusal_not_a_crash(tmp_path: Path):
    blocker = tmp_path / "tools"
    blocker.write_text("a file where the folder should be")  # so the folder cannot be made
    with serving(LINUX) as client, pytest.raises(Refusal) as refused:
        install.install(client, asset_for("gh_2.107.0_linux_amd64.tar.gz", LINUX, "linux"), blocker / "gh-2.107.0")
    assert refused.value.code == "github.install_failed"
