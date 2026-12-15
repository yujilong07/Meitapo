"""The sandbox an approved command runs in (decision 93).

A command the user approved still ran with the user's full rights: it could read ~/.ssh
or write anywhere. Here it runs in a bubblewrap mount namespace (no root needed):

- the system is read-only;
- the folders the work is in (the command's folder and the project's) are writable, and
  so is ~/.cache, where tools keep their caches; /tmp is private to the command (a socket
  there, such as ssh-agent's, is not reachable; tests still find their temp folders);
- secrets (`SECRET_PLACES`) and Meitapo's own data are hidden: an empty folder, or a
  file with /dev/null bound over it (its reads are refused).

Network is not confined: a command may fetch its packages, and each command is approved.

Where bubblewrap is missing or cannot make a namespace (a container that forbids it), the
command runs without a sandbox, as before, and the probe says why (`Note`, a stable
code); the command card shows it. Probes never raise.
"""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from meitapo.agent.workspace import SECRET_PLACES, Policy
from meitapo.hardware.types import Note

PROGRAM = "bwrap"
PROBE_TIMEOUT = 20  # seconds; bubblewrap starts in milliseconds, a stall is a failure
CACHES = (".cache",)  # relative to the home folder: written by tools, never secret


@dataclass(frozen=True)
class Confinement:
    """What one command may write and what it may not see. Built from the policy for the
    command's folder (`confine`), so the sandbox and the workspace rules agree."""

    program: str
    writable: tuple[Path, ...]
    hidden: tuple[Path, ...]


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


def confine(found: Probe, policy: Policy, folder: Path, project: bool = True) -> Confinement | None:
    """The confinement for a command that runs in `folder`, or None when there is no
    sandbox (the probe failed). `project` False: the project's own folder is not writable
    (a trial run works in a copy and must leave the original as it is)."""
    if found.program is None:
        return None
    return Confinement(program=found.program, writable=writable(policy, folder, project), hidden=hidden(policy))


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


def hidden(policy: Policy) -> tuple[Path, ...]:
    """Secrets and Meitapo's own data: never visible to a command."""
    home = policy.home.resolve()
    places = [(home / place).resolve() for place in SECRET_PLACES]
    places.extend(path.resolve() for path in policy.private)
    return tuple(dict.fromkeys(places))


def argv(confinement: Confinement, command: str, folder: Path) -> list[str]:
    """The command line that runs `command` (bash, as before) inside the sandbox."""
    args = [confinement.program, *_base_args()]
    for place in confinement.writable:
        args += ["--bind", str(place), str(place)]
    for place in confinement.hidden:
        if place.is_dir():
            args += ["--tmpfs", str(place)]
        elif place.exists():
            args += ["--ro-bind", "/dev/null", str(place)]  # a file: reading it is refused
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
