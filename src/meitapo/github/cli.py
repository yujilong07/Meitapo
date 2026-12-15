"""The GitHub CLI (gh) as a program: what it says about itself, the repository a project's
remote points at, and creating an issue or a pull request.

Every call goes through a runner (argv and stdin in, the finished process out), so the
parsers are tested without gh and the tests never reach the network. gh is started without
a shell, with prompts off, so it cannot wait for a terminal; arguments are never joined
into a string. The GitHub login is gh's: nothing here reads or stores it.
"""

from __future__ import annotations

import functools
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from meitapo.errors import Refusal

Runner = Callable[[list[str], str, float], subprocess.CompletedProcess[str]]

PROBE_TIMEOUT = 20.0  # seconds: gh's own answers are instant; a hang is a broken install
ISSUE_TIMEOUT = 120.0
TITLE_LENGTH = 256  # GitHub's limit for an issue title
BODY_LENGTH = 65536  # GitHub's limit for an issue body (characters, as counted here)
DETAIL_LENGTH = 300  # what gh said that is shown to the user

_VERSION = re.compile(r"gh version (\S+)")
# github.com remotes: https, ssh://, and the scp-like form git@github.com:owner/name.git
_REMOTE = re.compile(
    r"^(?:https?://(?:[^@/]+@)?github\.com/|ssh://(?:[^@/]+@)?github\.com(?::\d+)?/|(?:[^@/]+@)?github\.com:)"
    r"(?P<owner>[A-Za-z0-9_.-]+)/(?P<name>[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)  # fmt: skip
_ISSUE_URL = re.compile(r"^https://\S+/issues/\d+$")
_PULL_URL = re.compile(r"^https://\S+/pull/(?P<number>\d+)$")


def run(argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
    """Runs a program with the given input and returns what it printed. Raises OSError (no such
    program) or subprocess.TimeoutExpired; the callers decide what that means."""
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1", "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
    if os.name == "posix" and "GIT_SSH_COMMAND" not in env and not _custom_ssh():
        env["GIT_SSH_COMMAND"] = "ssh -o BatchMode=yes"  # a passphrase prompt would wait for a terminal that is not there
    return subprocess.run(
        argv, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, check=False, env=env,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )  # fmt: skip


@functools.cache
def _custom_ssh() -> bool:
    """The user's git has its own ssh command (core.sshCommand): it is theirs, and is not replaced."""
    try:
        done = subprocess.run(
            ["git", "config", "--get", "core.sshCommand"], capture_output=True, text=True, timeout=PROBE_TIMEOUT, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(done.stdout.strip())


@dataclass(frozen=True)
class Probe:
    version: str  # "" when gh did not say
    logged_in: bool | None  # None: not known (gh did not answer clearly)


def probe(binary: str, runner: Runner = run) -> Probe:
    """What the gh program says about itself. Never raises: an answer it cannot give is unknown."""
    version = ""
    logged_in: bool | None = None
    try:
        done = runner([binary, "--version"], "", PROBE_TIMEOUT)
        if done.returncode == 0:
            version = parse_version(done.stdout)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        done = runner([binary, "auth", "status"], "", PROBE_TIMEOUT)
        if done.returncode in (0, 1):  # gh: 0 logged in, 1 not logged in
            logged_in = done.returncode == 0
    except (OSError, subprocess.SubprocessError):
        pass
    return Probe(version=version, logged_in=logged_in)


def parse_version(text: str) -> str:
    """`gh version 2.107.0 (2026-...)` -> `2.107.0`; empty when the line is not there."""
    match = _VERSION.search(text)
    return match.group(1) if match else ""


def parse_remote(url: str) -> str | None:
    """The `owner/name` of a github.com remote URL; None for any other host or a malformed URL."""
    match = _REMOTE.match(url.strip())
    if match is None:
        return None
    return f"{match.group('owner')}/{match.group('name')}"


def create_issue(binary: str, repo: str, title: str, body: str, runner: Runner = run) -> str:
    """Creates an issue in `repo` (owner/name) and returns its address. The body goes in on
    stdin, so it is never a command-line argument. Raises Refusal `github.failed` with what gh
    said, when it fails or answers no address."""
    argv = [binary, "issue", "create", f"--repo={repo}", f"--title={title}", "--body-file=-"]
    try:
        done = runner(argv, body, ISSUE_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refusal(f"gh could not run: {exc}", "github.failed", detail=exc) from exc
    if done.returncode != 0:
        said = _last_line(done.stderr) or _last_line(done.stdout) or f"exit code {done.returncode}"
        raise Refusal(f"gh failed: {said}", "github.failed", detail=said)
    address = _issue_address(done.stdout)
    if address is None:
        raise Refusal("gh answered no issue address", "github.failed", detail="no issue address")
    return address


def create_pull(
    binary: str, repo: str, base: str, head: str, title: str, body: str, runner: Runner = run
) -> str:
    """Opens a pull request from `head` into `base` in `repo` (owner/name) and returns its address.
    The body goes in on stdin. When a pull request for the branch is already open (the same request
    made again after a failure) its address is returned. Raises Refusal `github.failed` with what gh
    said otherwise."""
    argv = [binary, "pr", "create", f"--repo={repo}", f"--base={base}", f"--head={head}", f"--title={title}", "--body-file=-"]
    try:
        done = runner(argv, body, ISSUE_TIMEOUT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Refusal(f"gh could not run: {exc}", "github.failed", detail=exc) from exc
    address = pull_address(done.stdout) or (pull_address(done.stderr) if "already exists" in done.stderr else None)
    if done.returncode != 0 and address is None:
        said = _last_line(done.stderr) or _last_line(done.stdout) or f"exit code {done.returncode}"
        raise Refusal(f"gh failed: {said}", "github.failed", detail=said)
    if address is None:
        raise Refusal("gh answered no pull request address", "github.failed", detail="no pull request address")
    return address


def pull_address(text: str) -> str | None:
    """The pull request address in what gh printed (its last line that is one)."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return next((line for line in reversed(lines) if _PULL_URL.match(line)), None)


def pull_number(address: str) -> int:
    match = _PULL_URL.match(address)
    return int(match.group("number")) if match else 0


def _issue_address(text: str) -> str | None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return next((line for line in reversed(lines) if _ISSUE_URL.match(line)), None)


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1][:DETAIL_LENGTH] if lines else ""
