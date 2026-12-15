"""The GitHub actions the user approves: an issue in a project's repository, made with gh.

The app keeps no GitHub login: gh holds it, and the app says when gh is not logged in
(`github.not_logged_in`) and never logs in itself. gh is the one on the system's PATH when
there is one; otherwise the pinned release is installed once into Meitapo's folder (github/
install.py) and that is shown to the user (`Installed`). Nothing is created unless the caller
asks for it with a title and body the user has seen (the route is the approval).

Errors the user sees are Refusals with codes the interface translates.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.errors import Refusal
from meitapo.github import cli, install

Source = Literal["system", "meitapo", ""]


class GithubStatus(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    available: bool  # a gh program is here (on the system or installed by Meitapo)
    version: str  # "" when gh did not say
    logged_in: bool | None  # None: not known
    source: Source  # "system": on PATH; "meitapo": installed by the app; "": none here
    path: str
    pinned_version: str  # what Meitapo installs when there is none


class Installed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: str
    path: str
    source: str  # the release file it came from


class IssueMade(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str
    installed: Installed | None = None  # set when this call installed gh


def _default_client() -> httpx.Client:
    return httpx.Client(timeout=60.0, follow_redirects=True)


class GithubService:
    def __init__(
        self,
        *,
        runner: cli.Runner = cli.run,
        client_factory: Callable[[], httpx.Client] = _default_client,
        root: Path | None = None,
        platform: tuple[str, str] | None = None,
    ) -> None:
        self._runner = runner
        self._client_factory = client_factory
        self._root = root or install.install_root()
        self._platform = platform or install.current_platform()
        self._lock = threading.Lock()  # one install at a time

    def status(self) -> GithubStatus:
        found = self._locate()
        pinned = install.pinned().version
        if found is None:
            return GithubStatus(available=False, version="", logged_in=None, source="", path="", pinned_version=pinned)
        path, source = found
        probe = cli.probe(path, self._runner)
        return GithubStatus(
            available=True, version=probe.version, logged_in=probe.logged_in,
            source=source, path=path, pinned_version=pinned,
        )  # fmt: skip

    def repo_of(self, folder: Path) -> str:
        """The `owner/name` of the GitHub remote `origin` of the project's folder. Raises
        `github.no_remote` when there is none (or it is not on github.com)."""
        try:
            done = self._runner(["git", "-C", str(folder), "remote", "get-url", "origin"], "", cli.PROBE_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as exc:
            raise Refusal(f"git could not run: {exc}", "github.failed", detail=exc) from exc
        repo = cli.parse_remote(done.stdout) if done.returncode == 0 else None
        if repo is None:
            raise Refusal("the project has no GitHub remote named origin", "github.no_remote")
        return repo

    def create_issue(self, folder: Path, title: str, body: str) -> IssueMade:
        """Creates the issue in the project's repository. Refuses an empty or too long title
        and an overlong body before anything runs; installs gh only when it is missing."""
        title = " ".join(title.split())
        if not title:
            raise Refusal("the issue has no title", "github.title_empty")
        if len(title) > cli.TITLE_LENGTH:
            raise Refusal(f"the title is longer than {cli.TITLE_LENGTH} characters", "github.title_long", limit=cli.TITLE_LENGTH)
        if len(body) > cli.BODY_LENGTH:
            raise Refusal(f"the body is longer than {cli.BODY_LENGTH} characters", "github.body_long", limit=cli.BODY_LENGTH)
        repo = self.repo_of(folder)
        binary, installed = self._ensure()
        if cli.probe(binary, self._runner).logged_in is False:
            raise Refusal("gh is not logged in to GitHub", "github.not_logged_in")
        url = cli.create_issue(binary, repo, title, body, self._runner)
        return IssueMade(url=url, installed=installed)

    def _locate(self) -> tuple[str, Source] | None:
        system = shutil.which("gh")
        if system:
            return system, "system"
        own = install.installed_program(self._root, self._platform[0])
        return (str(own), "meitapo") if own else None

    def _ensure(self) -> tuple[str, Installed | None]:
        """The gh program to run, installing the pinned release when there is none."""
        with self._lock:
            found = self._locate()
            if found is not None:
                return found[0], None
            os_name, arch = self._platform
            asset = install.select_asset(os_name, arch)
            if asset is None:
                raise Refusal(
                    f"there is no GitHub CLI for {os_name} {arch}", "github.platform", system=os_name, machine=arch
                )
            with self._client_factory() as client:
                program = install.install(client, asset, self._root)
            made = Installed(version=install.pinned().version, path=str(program), source=install.asset_url(asset))
            return str(program), made
