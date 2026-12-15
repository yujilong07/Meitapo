"""The GitHub service: what is checked before anything runs, when gh is installed, and what the
answer says (the installed program is shown; the login is gh's). No network, no real gh."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import httpx
import pytest

from meitapo.app.github import GithubService
from meitapo.errors import Refusal
from meitapo.github import install
from github_archives import LINUX, asset_for

URL = "https://github.com/owner/repo/issues/12"
FOLDER = Path("/projects/shop")


def done(code: int, out: str = "", err: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=code, stdout=out, stderr=err)


class FakeGh:
    """Answers git (the remote) and gh (version, login, issue) and records every call."""

    def __init__(self, *, remote: str = "git@github.com:owner/repo.git", logged_in: bool = True) -> None:
        self.remote = remote
        self.logged_in = logged_in
        self.calls: list[tuple[list[str], str]] = []

    def __call__(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), stdin))
        if argv[0] == "git":
            return done(0, self.remote + "\n") if self.remote else done(2, "", "no such remote")
        if argv[1:] == ["--version"]:
            return done(0, "gh version 2.107.0 (2026-12-10)\n")
        if argv[1:] == ["auth", "status"]:
            return done(0 if self.logged_in else 1)
        return done(0, URL + "\n")

    def gh_calls(self) -> list[list[str]]:
        return [argv for argv, _ in self.calls if argv[0] != "git"]


@pytest.fixture
def no_system_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)


@pytest.fixture
def system_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else None)


def service(tmp_path: Path, runner: FakeGh, **kwargs) -> GithubService:
    return GithubService(runner=runner, root=tmp_path / "tools" / "gh-2.107.0", platform=("linux", "amd64"), **kwargs)


def test_an_issue_goes_to_the_remote_repository_with_the_title_cleaned(system_gh, tmp_path: Path):
    runner = FakeGh()
    made = service(tmp_path, runner).create_issue(FOLDER, "  Fix   the\nlogin ", "## Steps\n- one")
    assert made.url == URL
    assert made.installed is None  # gh was already on the system: nothing was installed
    issue = [call for call in runner.calls if call[0][1:2] == ["issue"]]
    assert issue == [(["/usr/bin/gh", "issue", "create", "--repo=owner/repo", "--title=Fix the login", "--body-file=-"], "## Steps\n- one")]  # fmt: skip


@pytest.mark.parametrize(
    ("title", "body", "remote", "logged_in", "code"),
    [
        ("   ", "", "git@github.com:owner/repo.git", True, "github.title_empty"),
        ("x" * 257, "", "git@github.com:owner/repo.git", True, "github.title_long"),
        ("Title", "x" * 65537, "git@github.com:owner/repo.git", True, "github.body_long"),
        ("Title", "", "", True, "github.no_remote"),
        ("Title", "", "https://gitlab.com/owner/repo.git", True, "github.no_remote"),
        ("Title", "", "git@github.com:owner/repo.git", False, "github.not_logged_in"),
    ],
)
def test_a_refusal_comes_before_anything_is_created(system_gh, tmp_path: Path, title, body, remote, logged_in, code):
    runner = FakeGh(remote=remote, logged_in=logged_in)
    with pytest.raises(Refusal) as refused:
        service(tmp_path, runner).create_issue(FOLDER, title, body)
    assert refused.value.code == code
    assert not any(argv[1:2] == ["issue"] for argv, _ in runner.calls)  # no issue was made


def test_the_limits_are_said_with_their_numbers(system_gh, tmp_path: Path):
    with pytest.raises(Refusal) as refused:
        service(tmp_path, FakeGh()).create_issue(FOLDER, "x" * 300, "")
    assert refused.value.params == {"limit": "256"}


def test_a_missing_gh_is_installed_once_and_the_install_is_shown(no_system_gh, tmp_path: Path, monkeypatch):
    data = LINUX
    asset = asset_for("gh_2.107.0_linux_amd64.tar.gz", data, "linux")
    monkeypatch.setattr(install, "select_asset", lambda os_name, arch: asset)
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, content=data)

    runner = FakeGh()
    svc = service(tmp_path, runner, client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    first = svc.create_issue(FOLDER, "Fix login", "")
    assert first.installed is not None
    assert first.installed.version == "2.107.0"
    assert first.installed.source == install.asset_url(asset)
    assert first.installed.path == str(tmp_path / "tools" / "gh-2.107.0" / "bin" / "gh")
    assert requests == [install.asset_url(asset)]

    second = svc.create_issue(FOLDER, "Another", "")
    assert second.installed is None  # the installed program is used, nothing downloaded again
    assert len(requests) == 1
    assert all(argv[0] == first.installed.path for argv in runner.gh_calls())


def test_a_download_that_fails_is_refused_before_an_issue_is_made(no_system_gh, tmp_path: Path, monkeypatch):
    asset = asset_for("gh_2.107.0_linux_amd64.tar.gz", LINUX, "linux")
    monkeypatch.setattr(install, "select_asset", lambda os_name, arch: asset)
    svc = service(
        tmp_path, FakeGh(),
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404))),
    )  # fmt: skip
    with pytest.raises(Refusal) as refused:
        svc.create_issue(FOLDER, "Fix login", "")
    assert refused.value.code == "github.download_failed"


def test_a_system_without_a_release_is_refused_with_its_system_and_machine(no_system_gh, tmp_path: Path):
    svc = GithubService(runner=FakeGh(), root=tmp_path, platform=("freebsd", "riscv64"))
    with pytest.raises(Refusal) as refused:
        svc.create_issue(FOLDER, "Fix login", "")
    assert refused.value.code == "github.platform"
    assert refused.value.params == {"system": "freebsd", "machine": "riscv64"}


def test_status_says_where_gh_is_and_what_it_knows(system_gh, tmp_path: Path):
    status = service(tmp_path, FakeGh()).status()
    assert (status.available, status.version, status.logged_in, status.source) == (True, "2.107.0", True, "system")
    assert status.pinned_version == "2.107.0"


def test_status_without_gh_says_it_is_not_here_and_what_would_be_installed(no_system_gh, tmp_path: Path):
    status = service(tmp_path, FakeGh()).status()
    assert (status.available, status.version, status.logged_in, status.source) == (False, "", None, "")
    assert status.pinned_version == "2.107.0"


def test_status_finds_the_program_meitapo_installed(no_system_gh, tmp_path: Path):
    root = tmp_path / "tools" / "gh-2.107.0"
    (root / "bin").mkdir(parents=True)
    (root / "bin" / "gh").write_bytes(b"fake")
    status = GithubService(runner=FakeGh(logged_in=False), root=root, platform=("linux", "amd64")).status()
    assert (status.source, status.path, status.logged_in) == ("meitapo", str(root / "bin" / "gh"), False)


def test_the_remote_is_read_from_origin_of_the_project_folder(system_gh, tmp_path: Path):
    runner = FakeGh(remote="https://github.com/owner/repo")
    assert service(tmp_path, runner).repo_of(FOLDER) == "owner/repo"
    assert runner.calls[0][0] == ["git", "-C", str(FOLDER), "remote", "get-url", "origin"]


def test_a_git_that_hangs_is_a_refusal_not_a_crash(system_gh, tmp_path: Path):
    def hangs(argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=argv, timeout=timeout)

    with pytest.raises(Refusal) as refused:
        service(tmp_path, hangs).repo_of(FOLDER)
    assert refused.value.code == "github.failed"
