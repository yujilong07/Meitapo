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
    kind: Kind | None = None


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


def local_command(command: str, root: Path, chain: Toolchain | None) -> str:
    """Run the command's program from the project's own `bin` folder when it is there:
    `uvicorn app:app` -> `.venv/bin/uvicorn app:app`, `pip install x` -> `.venv/bin/pip …`.
    A bare `pip` or `python3` would use the system's, which most systems refuse to change."""
    if chain is None or not chain.bin:
        return command
    stripped = command.strip()
    first = stripped.split(maxsplit=1)[0] if stripped else ""
    if not first or "/" in first or "=" in first:
        return command
    for name in (first, "python" if re.fullmatch(r"python3(\.\d+)?", first) else ""):
        if name and (root / chain.bin / name).exists():
            return f"{chain.bin}/{name}{stripped[len(first):]}"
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


def install_command(chain: Toolchain, root: Path, package: str) -> str:
    return fill(chain.install, root, chain, package=shlex.quote(package))
