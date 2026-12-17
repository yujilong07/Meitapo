"""The sandbox an approved command runs in (decision 93).

A command the user approved still ran with the user's full rights: it could read ~/.ssh
or write anywhere. Here it runs in a bubblewrap mount namespace (no root needed):

- the system is read-only;
- the folders the work is in (the command's folder and the project's) are writable, and
  so is ~/.cache, where tools keep their caches; /tmp is private to the command (a socket
  there, such as ssh-agent's, is not reachable; tests still find their temp folders);
- secrets (`SECRET_PLACES`) and Meitapo's own data are hidden: an empty folder, or a
  file with /dev/null bound over it (its reads are refused); so are the credential sockets
  of the session (ssh-agent, gpg-agent, the keyring);
- what runs code later outside the sandbox is read-only even in the writable folders: the git
  hooks and config (`.git/hooks`, `.git/config`) and the files of `CODE_RUNNERS` that are
  there (a CI workflow, `.githooks`): a command that planted a hook there would run it with
  the user's full rights at the next commit;
- the secret files of the project (`.env`, a key: `secretfiles.holds_values`) show what their sample
  shows (`.env.example`), or nothing when there is none, and cannot be changed: the command runs with
  values that are no one's (decision 119);
- environment variables that look like secrets (`*_TOKEN`, `*_API_KEY`, `SSH_AUTH_SOCK`…) are
  not passed on.

Network is not confined: a command may fetch its packages, and each command is approved. So the
sandbox limits what a command does by mistake or by a prompt it was fed; it is not a wall against a
program written to get out (the session's D-Bus, in an abstract socket, is still reachable).

Where bubblewrap is missing or cannot make a namespace (a container that forbids it), the
command runs without a sandbox, as before, and the probe says why (`Note`, a stable
code); the command card shows it. Probes never raise.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from meitapo import secretfiles
from meitapo.agent.workspace import CODE_RUNNERS, SECRET_PLACES, Policy
from meitapo.hardware.types import Note

PROGRAM = "bwrap"
PROBE_TIMEOUT = 20  # seconds; bubblewrap starts in milliseconds, a stall is a failure
CACHES = (".cache",)  # relative to the home folder: written by tools, never secret
# What git runs by itself, besides CODE_RUNNERS: a hook, and the config (core.hooksPath, core.fsmonitor and
# the aliases run commands). `git config` and `git remote add` fail in a sandbox for it; git's own writes
# (commits, branches, the index) are not affected.
GIT_RUNS = ((".git", "hooks"), (".git", "config"))
# Where the search for the project's secret files does not go: dependencies, caches and what git keeps.
MASK_SKIP = {".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".tox", ".mypy_cache", ".pytest_cache", "target"}
MASK_DEPTH = 8
MASK_LOOKED_AT = 200_000  # entries, in all: a search of a huge tree stops here
# Sockets of the session that hand out credentials, under $XDG_RUNTIME_DIR (the agent's keys, the keyring).
RUNTIME_SECRETS = ("gnupg", "keyring", "gcr", "ssh-agent.socket")
# An environment variable that looks like a secret is not passed to a command.
_SECRET_ENV = re.compile(
    r"TOKEN|SECRET|PASSWORD|PASSWD|PASSPHRASE|CREDENTIAL|API_?KEY|ACCESS_?KEY|PRIVATE_?KEY|(^|_)KEY$|"
    r"^(SSH_AUTH_SOCK|SSH_AGENT_PID|GPG_AGENT_INFO)$|^(AWS|AZURE)_"
)


@dataclass(frozen=True)
class Confinement:
    """What one command may write and what it may not see. Built from the policy for the
    command's folder (`confine`), so the sandbox and the workspace rules agree."""

    program: str
    writable: tuple[Path, ...]
    hidden: tuple[Path, ...]
    readonly: tuple[Path, ...] = ()  # inside a writable folder: what runs code later (`protected`)
    unset: tuple[str, ...] = ()  # environment variables that are not passed on (`secret_env`)
    # A secret file of the project -> what is seen in its place: its sample, or /dev/null (`masked`).
    masked: dict[Path, Path] = field(default_factory=dict)


@dataclass(frozen=True)
class Probe:
    """Whether commands can run sandboxed here: the bubblewrap to use, or None with the
    note that says why not (a stable code; the English message is the fallback)."""

    program: str | None
    note: Note | None = None


def probe(
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> Probe:
    """Find bubblewrap and check that it makes a sandbox on this machine: one harmless
    command inside it. Never raises: a failure is a Probe with a note."""
    program = which(PROGRAM)
    if program is None:
        return Probe(None, Note(code="sandbox.missing", message="bubblewrap (bwrap) is not installed: commands run without a sandbox"))
    try:
        done = run(
            [program, *_base_args(), "--", "true"],
            capture_output=True, timeout=PROBE_TIMEOUT, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        return Probe(None, Note(code="sandbox.failed", message=f"bubblewrap did not run: {exc}"))
    if done.returncode != 0:
        lines = done.stderr.decode(errors="replace").strip().splitlines()
        reason = lines[-1] if lines else f"exit code {done.returncode}"
        return Probe(None, Note(code="sandbox.failed", message=f"bubblewrap cannot make a sandbox here: {reason}"))
    return Probe(program, None)


def confine(
    found: Probe, policy: Policy, folder: Path, project: bool = True, env: Mapping[str, str] | None = None
) -> Confinement | None:
    """The confinement for a command that runs in `folder`, or None when there is no
    sandbox (the probe failed). `project` False: the project's own folder is not writable
    (a trial run works in a copy and must leave the original as it is). `env`: the
    environment the command would get (this process's, by default)."""
    if found.program is None:
        return None
    env = os.environ if env is None else env
    places = writable(policy, folder, project)
    caches = {(policy.home / place).resolve() for place in CACHES}
    return Confinement(
        program=found.program, writable=places, hidden=hidden(policy, env), readonly=protected(places),
        unset=secret_env(env), masked=masked(tuple(place for place in places if place not in caches)),
    )


def writable(policy: Policy, folder: Path, project: bool = True) -> tuple[Path, ...]:
    """The folders a command may write: where it runs and the project's folder. Never the
    home folder or the disk's root (a command run in ~ writes its own folder only, and
    ~/.bashrc stays read-only)."""
    home = policy.home.resolve()
    roots = [folder.resolve()]
    if project and policy.base is not None:
        roots.append(policy.base.resolve())
    roots.extend((home / place).resolve() for place in CACHES)
    out: list[Path] = []
    for root in roots:
        if root in (home, Path(root.anchor)) or not root.is_dir() or root in out:
            continue
        out.append(root)
    return tuple(out)


def hidden(policy: Policy, env: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """Secrets and Meitapo's own data: never visible to a command. Also the session's
    credential sockets (the agent's keys), where there are any."""
    home = policy.home.resolve()
    places = [(home / place).resolve() for place in SECRET_PLACES]
    places.extend(path.resolve() for path in policy.private)
    env = os.environ if env is None else env
    runtime = env.get("XDG_RUNTIME_DIR") or (f"/run/user/{os.getuid()}" if hasattr(os, "getuid") else "")
    if runtime:
        places.extend((Path(runtime) / name).resolve() for name in RUNTIME_SECRETS)
    return tuple(dict.fromkeys(places))


def protected(places: tuple[Path, ...]) -> tuple[Path, ...]:
    """What inside the writable folders runs code later, outside the sandbox: made read-only.
    Only what exists (a path that is not there cannot be bound), at the folder's top level."""
    found = [
        place.joinpath(*runner)
        for place in places
        for runner in (*GIT_RUNS, *CODE_RUNNERS)
        if place.joinpath(*runner).exists()
    ]
    return tuple(dict.fromkeys(found))


def masked(places: tuple[Path, ...]) -> dict[Path, Path]:
    """The secret files (`.env`, a key) in the folders a command may write, each with what a command sees in its
    place: the sample beside it, else /dev/null (empty). A file a command makes later is masked at the next one."""
    found: dict[Path, Path] = {}
    looked = 0
    for place in places:
        for folder, dirs, names in os.walk(place):
            depth = len(Path(folder).relative_to(place).parts)
            dirs[:] = [] if depth >= MASK_DEPTH else sorted(d for d in dirs if d not in MASK_SKIP)
            looked += len(names)
            for name in names:
                path = Path(folder) / name
                if secretfiles.holds_values(name) and path not in found and path.is_file():  # a broken link is not
                    found[path] = secretfiles.sample_for(path) or Path(os.devnull)
            if looked > MASK_LOOKED_AT:
                return found
    return found


@dataclass(frozen=True)
class Sample:
    """What a command sees in place of a secret file of the project, by names the user knows: relative to the
    folder it runs in. `sample` is "" when it sees an empty file."""

    file: str
    sample: str


def samples(confinement: Confinement | None, folder: Path) -> list[Sample]:
    """The secret files `confinement` masks, as the sheet and the cards say them. Without a sandbox nothing is
    masked: the program reads the file itself."""
    if confinement is None:
        return []
    root = folder.resolve()
    return sorted(
        (Sample(_relative(file, root), "" if shown == Path(os.devnull) else _relative(shown, root)) for file, shown in confinement.masked.items()),
        key=lambda found: found.file,
    )


def _relative(path: Path, root: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


def secret_env(env: Mapping[str, str]) -> tuple[str, ...]:
    """The names of the environment variables that look like secrets: not passed to a command."""
    return tuple(sorted(name for name in env if _SECRET_ENV.search(name.upper())))


def argv(confinement: Confinement, command: str, folder: Path) -> list[str]:
    """The command line that runs `command` (bash, as before) inside the sandbox."""
    args = [confinement.program, *_base_args()]
    for place in confinement.writable:
        args += ["--bind", str(place), str(place)]
    for place in confinement.hidden:
        if place.is_dir():
            args += ["--tmpfs", str(place)]
        elif place.exists():
            args += ["--ro-bind", "/dev/null", str(place)]  # a file (or a socket): reading it is refused
    for secret, shown in confinement.masked.items():  # after the writable folders they lie in
        args += ["--ro-bind", str(shown), str(secret)]
    for place in confinement.readonly:  # after the writable folders it lies in
        args += ["--ro-bind", str(place), str(place)]
    for name in confinement.unset:
        args += ["--unsetenv", name]
    args += ["--chdir", str(folder), "--", "bash", "-lc", command]
    return args


def _base_args() -> list[str]:
    # Mounts shared by the probe and every command: the system read-only, a fresh /dev and
    # /proc, a private /tmp. The command dies with Meitapo's worker.
    return [
        "--die-with-parent",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
    ]  # fmt: skip
