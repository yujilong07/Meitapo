"""The GitHub actions the user approves: an issue, or a pull request, in a project's repository.

The app keeps no GitHub login: gh holds it, and the app says when gh is not logged in
(`github.not_logged_in`) and never logs in itself. gh is the one on the system's PATH when
there is one; otherwise the pinned release is installed once into Meitapo's folder (github/
install.py) and that is shown to the user (`Installed`). Nothing is created unless the caller
asks for it with a title and body the user has seen (the route is the approval).

A pull request is a branch made from the user's checkout with one commit of the files they chose,
pushed to `origin`, and opened with gh (github/pull.py, decision 98): the sheet that shows the files,
the branch and the text is the approval for all of it.

Errors the user sees are Refusals with codes the interface translates.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.errors import Refusal
from meitapo.github import cli, install, listing, pull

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


class PullFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str  # relative to the repository's top folder
    state: pull.State
    secret: bool  # looks like a secret: listed, never committed
    selected: bool  # ticked in the sheet at first


class PullState(BaseModel):
    """What the pull request sheet starts from (nothing has been changed)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    current: str  # the branch checked out; "" when HEAD is detached
    base: str  # where the pull request goes, unless the user says otherwise
    branch: str  # the new branch, or `current` when only the push and the pull request are left
    resume: bool  # the work is already committed on `current`
    files: list[PullFile]


class PullMade(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    url: str
    number: int
    branch: str
    repo: str  # owner/name
    head: str  # the commit that was pushed and opened as the pull request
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

    def program(self) -> str | None:
        """The gh program to run now (the system's, else the one Meitapo installed); None when there is none.
        Never installs: a pull request is only looked at, or merged, with a gh that is already here."""
        found = self._locate()
        return found[0] if found else None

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

    def pulls(self, folder: Path) -> tuple[str, tuple[listing.Listed, ...]]:
        """The repository (owner/name) and its pull requests, to draw on its history. Reads only, and with a
        gh already here: looking never installs one."""
        repo = self.repo_of(folder)
        binary = self.program()
        if binary is None:
            raise Refusal("there is no GitHub CLI here", "github.no_gh")
        return repo, listing.list_pulls(binary, repo, self._runner)

    def create_issue(self, folder: Path, title: str, body: str) -> IssueMade:
        """Creates the issue in the project's repository. Refuses an empty or too long title
        and an overlong body before anything runs; installs gh only when it is missing."""
        title = self._check_title(title, body)
        repo = self.repo_of(folder)
        binary, installed = self._ensure()
        if cli.probe(binary, self._runner).logged_in is False:
            raise Refusal("gh is not logged in to GitHub", "github.not_logged_in")
        url = cli.create_issue(binary, repo, title, body, self._runner)
        return IssueMade(url=url, installed=installed)

    def pull_state(self, folder: Path, chosen: Collection[Path] = (), title: str = "") -> PullState:
        """What a pull request from the project's folder would be: the files that differ from HEAD (those
        in `chosen`, the ones the work changed, ticked; all but secrets when none is), the branch it
        would be made on and the base it goes to. Changes nothing."""
        top = pull.top_of(folder, self._runner)
        if not pull.has_commit(folder, self._runner):
            raise Refusal("the repository has no commit yet", "github.no_commits")
        files = pull.changed_files(folder, self._runner)
        wanted = {p.resolve() for p in chosen}
        by_the_work = {f.path for f in files if not f.secret and (top / f.path).resolve() in wanted}
        if by_the_work:
            selected = by_the_work
        elif wanted:
            selected = set()  # the work's files are all committed already: nothing to tick
        else:
            selected = {f.path for f in files if not f.secret}  # nothing says what the work changed: all but secrets
        current = pull.current_branch(folder, self._runner)
        base = pull.default_base(folder, self._runner)
        resume = current.startswith(pull.BRANCH_PREFIX) and not selected and (pull.ahead(folder, base, self._runner) or 0) > 0
        return PullState(
            current=current, base=base, resume=resume,
            branch=current if resume else pull.slug(title, pull.branches(folder, self._runner)),
            files=[PullFile(path=f.path, state=f.state, secret=f.secret, selected=f.path in selected) for f in files],
        )  # fmt: skip

    def suggest_branch(self, folder: Path, title: str) -> str:
        """A branch name for the title that no local branch has."""
        return pull.slug(title, pull.branches(folder, self._runner))

    def pull_diff(self, folder: Path, files: list[str], base: str, resume: bool, limit: int = pull.DIFF_LENGTH) -> str:
        """The change as the model reads it to describe it (the chosen files, or the branch's commits),
        cut to `limit` characters."""
        if resume:
            return pull.branch_diff(folder, base, self._runner, limit)
        return pull.diff_text(folder, files, self._runner, limit)

    def create_pull(self, folder: Path, branch: str, base: str, files: list[str], title: str, body: str) -> PullMade:
        """Commits `files` on `branch`, pushes it and opens the pull request into `base`. Everything that
        can be refused is refused before anything changes; gh is installed only when it is missing.
        `branch` already checked out with its files committed: carry on from the push."""
        title = self._check_title(title, body)
        branch, base = pull.check_branch(branch), pull.check_branch(base)
        repo = self.repo_of(folder)
        binary, installed = self._ensure()
        if cli.probe(binary, self._runner).logged_in is False:
            raise Refusal("gh is not logged in to GitHub", "github.not_logged_in")
        if not pull.has_commit(folder, self._runner):
            raise Refusal("the repository has no commit yet", "github.no_commits")
        if pull.current_branch(folder, self._runner) == branch:
            # The branch is the user's now (a commit made here whose push failed): files that still differ from
            # HEAD would be a second commit onto it, which is refused; files already committed are the same
            # request made again, and it carries on from the push.
            dirty = {c.path for c in pull.changed_files(folder, self._runner)}
            if any(path in dirty for path in files):
                raise Refusal(f"a branch named {branch} already exists", "github.branch_exists", branch=branch)
            if pull.ahead(folder, base, self._runner) == 0:
                raise Refusal("there is nothing on this branch that the base does not have", "github.no_changes")
        else:
            self._check_files(folder, files)
            pull.check_identity(folder, self._runner)
            pull.open_branch(folder, branch, files, f"{title}\n\n{body}".rstrip() + "\n", self._runner)
        pull.push(folder, branch, self._runner)
        head = pull.head_of(folder, branch, self._runner)
        url = cli.create_pull(binary, repo, base, branch, title, body, self._runner)
        return PullMade(url=url, number=cli.pull_number(url), branch=branch, repo=repo, head=head, installed=installed)

    def _check_files(self, folder: Path, files: list[str]) -> None:
        """Each file is one that differs from HEAD inside the project's folder, and none holds a secret."""
        if not files:
            raise Refusal("no file is chosen for the pull request", "github.no_changes")
        known = {c.path: c for c in pull.changed_files(folder, self._runner)}
        for path in files:
            found = known.get(path)
            if found is None:
                raise Refusal(f"{path} has no change to commit", "github.bad_file", path=path)
            if found.secret:
                raise Refusal(f"{path} looks like a secret and is not committed", "github.secret_file", path=path)

    @staticmethod
    def _check_title(title: str, body: str) -> str:
        title = " ".join(title.split())
        if not title:
            raise Refusal("the pull request has no title", "github.title_empty")
        if len(title) > cli.TITLE_LENGTH:
            raise Refusal(f"the title is longer than {cli.TITLE_LENGTH} characters", "github.title_long", limit=cli.TITLE_LENGTH)
        if len(body) > cli.BODY_LENGTH:
            raise Refusal(f"the body is longer than {cli.BODY_LENGTH} characters", "github.body_long", limit=cli.BODY_LENGTH)
        return title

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
