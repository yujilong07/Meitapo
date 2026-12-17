"""Toolchains: how a project in some language is set up, checked and started.

The recipes are data (catalog/toolchains.toml); this module only reads them and fills
them in. Nothing here knows a framework: Meitapo checks a project the way its user
would use it (see agent/trial.py), and a toolchain says only how to install and start.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
import tomllib
from functools import cache
from importlib import resources
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from meitapo.agent import facts

Kind = Literal["server", "program", "library"]


class Toolchain(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    detect: tuple[str, ...]
    manifest: str = ""
    setup: str = ""
    check: str = ""
    install: str = ""
    missing: tuple[str, ...] = ()
    packages: dict[str, str] = {}
    bin: str = ""
    start: str = ""
    load: str = ""
    usage: str = ""  # a library's usage script, written by the model from the request
    use: str = ""  # runs it: {file}
    kind: Kind | None = None
    records: bool = True  # `install` writes the package into the manifest itself (npm, cargo, go; not pip)


@cache
def toolchains() -> tuple[Toolchain, ...]:
    text = resources.files("meitapo.catalog").joinpath("toolchains.toml").read_text(encoding="utf-8")
    return tuple(Toolchain.model_validate(entry) for entry in tomllib.loads(text).get("toolchain", []))


def detect(paths: list[str]) -> Toolchain | None:
    """The toolchain of a project, from its files' paths (relative to its folder)."""
    for chain in toolchains():
        if any(fnmatch.fnmatch(path, pattern) for pattern in chain.detect for path in paths):
            return chain
    return None


def fill(template: str, root: Path, chain: Toolchain, **values: str) -> str:
    """A recipe command with its placeholders filled in for this project."""
    python = f"{chain.bin}/python" if chain.bin and (root / chain.bin / "python").exists() else "python3"
    text = template.replace("{python}", python)
    for name, value in values.items():
        text = text.replace("{" + name + "}", value)
    return text


def local_command(command: str, root: Path, chain: Toolchain | None, *, cwd: Path | None = None) -> str:
    """Run the command's program from the project's own `bin` folder when it is there:
    `uvicorn app:app` -> `.venv/bin/uvicorn app:app`. Python installs and test commands
    also create/use a project venv when one does not exist, never the system interpreter."""
    if chain is None or not chain.bin:
        return command
    stripped = command.strip()
    first = stripped.split(maxsplit=1)[0] if stripped else ""
    if not first or "/" in first or "=" in first:
        return command
    bindir = chain.bin if cwd is None or cwd == root else shlex.quote(str(root / chain.bin))
    python = f"{bindir}/python"
    venv = chain.bin.removesuffix("/bin") if cwd is None or cwd == root else shlex.quote(str(root / chain.bin.removesuffix("/bin")))
    manifest = chain.manifest if cwd is None or cwd == root else shlex.quote(str(root / chain.manifest))

    # A model often reaches for `pip install` or `pytest` before it has made a
    # requirements file. Keep that recovery inside the project; a global install
    # pollutes the user's Python and can still leave the project unable to import.
    if chain.id == "python" and first in ("pip", "pip3") and stripped[len(first):].lstrip().startswith("install "):
        rest = stripped[len(first):].lstrip()
        if (root / chain.bin / "python").exists():
            pip = f"{bindir}/pip"
            return f"{pip} {rest}" if (root / chain.bin / "pip").exists() else f"{python} -m pip {rest}"
        return f"python3 -m venv {venv} && {python} -m pip {rest}"

    if chain.id == "python" and first in ("pytest", "py.test") and not (root / chain.bin / first).exists():
        args = stripped[len(first):].lstrip()
        install = (
            f"{python} -m pip install --quiet -r {manifest} pytest"
            if chain.manifest and (root / chain.manifest).is_file()
            else f"{python} -m pip install --quiet pytest"
        )
        return f"python3 -m venv {venv} && {install} && {python} -m pytest {args}".rstrip()

    if chain.id == "python" and first in ("python", "python3"):
        rest = stripped[len(first):]
        if rest.lstrip().startswith("-m pip install"):
            pip_args = rest.lstrip()[len("-m pip"):].lstrip()
            if (root / chain.bin / "python").exists():
                pip = f"{bindir}/pip"
                if pip_args.startswith("install ") and (root / chain.bin / "pip").exists():
                    return f"{pip} {pip_args}"
                return f"{python} -m pip {pip_args}"
            return (
                f"python3 -m venv {venv} && "
                f"{python} -m pip {pip_args}"
            )
        if rest.lstrip().startswith("-m pytest") and not (root / chain.bin / "python").exists():
            install = (
                f"{python} -m pip install --quiet -r {manifest} pytest"
                if chain.manifest and (root / chain.manifest).is_file()
                else f"{python} -m pip install --quiet pytest"
            )
            return f"python3 -m venv {venv} && {install} && {python} {rest.lstrip()}"

    for name in (first, "python" if re.fullmatch(r"python3(\.\d+)?", first) else ""):
        if name and (root / chain.bin / name).exists():
            prefix = bindir if chain.id == "python" else chain.bin
            return f"{prefix}/{name}{stripped[len(first):]}"
    return command


def missing_package(chain: Toolchain, output: str, root: Path) -> str | None:
    """The package to install when the output says a dependency is missing; None when
    the name is the project's own module (`models.reviews` is a wrong import, and a
    package called "models" on the index is somebody else's code)."""
    for pattern in chain.missing:
        found = re.search(pattern, output)
        if found:
            name = found.group(1)
            if chain.id == "python":
                name = name.split(".")[0]
            elif name.startswith("@"):
                name = "/".join(name.split("/")[:2])  # @scope/package/sub -> @scope/package
            else:
                name = name.split("/")[0]
            if _ours(root, name):
                return None
            return chain.packages.get(name, name)
    return None


def _ours(root: Path, name: str) -> bool:
    """The project has a module of this name, at any depth (`from models import Item`
    inside shop/ means shop/models.py: a wrong import, not a package to download)."""
    if (root / name).exists() or any(root.glob(f"{name}.*")):
        return True
    return any(path.stem == name or name in path.relative_to(root).parts[:-1] for path in facts.code_files(root))


def with_package(chain: Toolchain, root: Path, package: str) -> str | None:
    """The manifest's text with `package` added, for a toolchain whose install does not record it (pip), or None:
    it records itself, the project has no manifest (none is made for one package), or the package is listed."""
    if chain.records or not chain.manifest:
        return None
    try:
        text = (root / chain.manifest).read_text(encoding="utf-8")
    except OSError:
        return None
    if _listed(package, text.splitlines()):
        return None
    return text + ("" if not text or text.endswith("\n") else "\n") + package + "\n"


# A command that installs packages (any manager): a cheap, bounded step, however many a project lacks.
_INSTALLS = re.compile(r"\b(?:pip3?|npm|yarn|pnpm|cargo|composer|gem)\s+(?:install|i|add)\b|\bgo\s+(?:get|install)\b")


def installs(command: str) -> bool:
    return _INSTALLS.search(command) is not None


_PIP_INSTALL = re.compile(r"\bpip3?\s+install\b([^|;&\n]*)")
_PIP_TAKES_VALUE = {"-r", "--requirement", "-c", "--constraint", "-e", "--editable", "-i", "--index-url", "--extra-index-url", "-f", "--find-links", "-t", "--target"}
_PIP_OWN = {"pip", "setuptools", "wheel"}  # installed or updated with the tool itself, never a project's dependency


def unrecorded(chain: Toolchain, root: Path, command: str) -> list[str]:
    """The packages a command pip-installs that the project's requirements file does not list, as written in the
    command (`pytz==2024.1`). [] for a toolchain whose install records itself, a project with no manifest, and
    an install from a file, a path or a URL: those name no package."""
    if chain.records or not chain.manifest:
        return []
    try:
        lines = (root / chain.manifest).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    found: list[str] = []
    for match in _PIP_INSTALL.finditer(command.replace("'", "").replace('"', "")):
        words = match.group(1).split()
        skip = False
        for word in words:
            if skip:
                skip = False
            elif word in _PIP_TAKES_VALUE:
                skip = True
            elif not word.startswith("-") and "/" not in word and ":" not in word and "." not in word.split("==")[0]:
                if _requirement(word)[0] not in _PIP_OWN and not _listed(word, lines) and word not in found:
                    found.append(word)
    return found


def set_aside(chain: Toolchain, root: Path, command: str) -> str:
    """The manifest's comment that names a package the command pip-installs and no line lists ("# x must NOT be
    installed", "# x==1.0"): the project decided about it. "" when there is none."""
    wanted = {_requirement(package)[0] for package in unrecorded(chain, root, command)}
    if not wanted:
        return ""
    for line in (_read(root / chain.manifest)).splitlines():
        if line.lstrip().startswith("#") and wanted & {_requirement(word)[0] for word in line.replace("#", " ").split()}:
            return line.strip()
    return ""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _requirement(requirement: str) -> tuple[str, frozenset[str]]:
    """The name in a requirements line as pip compares it, and its extras: `Flask_SQLAlchemy[x]>=2` ->
    (`flask-sqlalchemy`, {`x`})."""
    head = re.split(r"[\s<>=!~;@#]", requirement.strip(), maxsplit=1)[0]
    name, _, rest = head.partition("[")
    extras = frozenset(extra.strip().lower() for extra in rest.rstrip("]").split(",") if extra.strip())
    return re.sub(r"[-_.]+", "-", name).lower(), extras


def _listed(requirement: str, lines: list[str]) -> bool:
    """A line of the file asks for this package with the extras wanted: an extra is a package of its own (pydantic's
    e-mail extra brings email-validator), so `pydantic>=2` does not list `pydantic[email]`."""
    name, extras = _requirement(requirement)
    return any(n == name and extras <= more for n, more in map(_requirement, lines))


def install_command(chain: Toolchain, root: Path, package: str) -> str:
    return fill(chain.install, root, chain, package=shlex.quote(package))
