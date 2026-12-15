"""Where the model may look and write, and when the user must be asked.

The model names any path (absolute, ~/..., or relative to the home folder);
this module turns it into a real path, following every symlink, and decides:

    secrets (~/.ssh, keyrings, browser profiles...)  never
    Meitapo's own data (settings, chats)             never written
    outside the home folder                          read only, after asking
    reading in a trusted folder                      at once
    reading anywhere else in home                    after asking (once / always)
    writing                                          a diff the user approves,
                                                     or at once in a folder
                                                     trusted with "auto" access
    version-control internals (.git)                 never written

"Trusted folders" are what the user granted with "always" (or added in the
sidebar); they persist in settings.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

# "read": the model reads here without asking; changes still need approval.
# "auto": changes here are applied without asking too (they can be undone).
Access = Literal["read", "auto"]
PROTECTED_PARTS = {".git", ".hg", ".svn"}
# Files that run code when something happens (a commit, a push, a CI run, a folder opened), with the
# rights of the user or of the repository's account: a change there is asked about even in an "auto"
# folder, and a sandboxed command may not write them (agent/sandbox.py). Each entry is the folder or
# file's names in a row, anywhere below the home folder.
CODE_RUNNERS = (
    (".github", "workflows"), (".github", "actions"), (".githooks",), (".husky",), (".pre-commit-config.yaml",),
    ("lefthook.yml",), (".lefthook.yml",), (".gitlab-ci.yml",), (".circleci",), (".travis.yml",), ("Jenkinsfile",),
    ("azure-pipelines.yml",), ("bitbucket-pipelines.yml",), (".envrc",), (".vscode", "tasks.json"),
)  # fmt: skip
# Relative to the home folder: credentials and private data the model never sees.
SECRET_PLACES = (
    ".ssh", ".gnupg", ".password-store", ".local/share/keyrings", ".pki", ".aws", ".azure", ".kube",
    ".docker/config.json", ".netrc", ".git-credentials", ".mozilla", ".thunderbird", ".config/google-chrome",
    ".config/chromium", ".config/BraveSoftware", ".config/vivaldi", ".config/Signal", ".config/discord",
    ".local/share/TelegramDesktop", ".var/app", ".config/gh",
)  # fmt: skip


class Workspace(BaseModel):
    """A trusted folder."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    path: str  # absolute
    access: Access = "read"

    @field_validator("access", mode="before")
    @classmethod
    def _old_values(cls, value: object) -> object:
        return "read" if value == "write" else value  # settings from before "auto" existed

    @property
    def root(self) -> Path:
        return Path(self.path).resolve()


class PathError(ValueError):
    """The model asked for a path it may never use (shown to the model as the tool result)."""


@dataclass(frozen=True)
class AccessNeeded:
    """Reading `folder` needs the user's permission first."""

    folder: Path
    allow_always: bool  # False for very broad folders (home, /): only "once"


@dataclass(frozen=True)
class Policy:
    home: Path
    trusted: tuple[Workspace, ...] = ()
    granted_once: frozenset[Path] = frozenset()  # folders allowed for this chat only
    private: tuple[Path, ...] = ()  # e.g. Meitapo's own data folder: never written, never read
    # Where a relative path starts: a project's folder in its chats, else the home folder.
    # Gemma 4 wrote `app/core/config.py` meaning the project's; it landed in ~/app.
    base: Path | None = None
    # Outside a project: the folder the task's request names, where a relative path starts
    # (as a shell's current folder). Qwen3 1.7B listed ~/…/py-multi-part, then `inventory`
    # meaning the folder in it, and was asked for access to the home folder. Unlike `base`,
    # it does not make the folder a project.
    start: Path | None = None

    def locate(self, path: str) -> Path:
        raw = path.strip() or "~"
        if raw == "~" or raw.startswith("~/"):
            candidate = self.home / raw[2:]
        else:
            candidate = Path(raw)
            if not candidate.is_absolute():
                candidate = (self.base or self.start or self.home) / candidate
        real = candidate.resolve()
        if self._secret(real):
            raise PathError(f"{path} holds private credentials; it is never accessible")
        if self._private(real):
            raise PathError(f"{path} belongs to Meitapo itself")
        return real

    def reachable(self, path: Path) -> bool:
        """`path` (resolved: a symlink counts as what it points to) is neither secret nor
        Meitapo's own. Every file a search or a walk opens is checked, not only the folder
        it starts from: ~/.local/share holds meitapo/ and keyrings/."""
        try:
            real = path.resolve()
        except (OSError, RuntimeError):
            return False
        return not self._secret(real) and not self._private(real)

    def encloses(self, path: Path) -> bool:
        """`path` (a folder) holds a secret or Meitapo's own data somewhere inside it: a
        command's rule never covers it (`grep -r key ~` reads ~/.ssh; agent/permissions.py)."""
        try:
            real = path.resolve()
        except (OSError, RuntimeError):
            return True
        return any(_inside(root, real) for root in (*self._secret_roots, *self._private_roots))

    def _private(self, real: Path) -> bool:
        return any(_inside(real, private) for private in self._private_roots)

    # Resolved once per policy: a search checks every file it walks (`reachable`), and
    # resolving the 21 secret places for each one made a search over 20k files take 11 s.
    @cached_property
    def _secret_roots(self) -> tuple[Path, ...]:
        return tuple((self.home / place).resolve() for place in SECRET_PLACES)

    @cached_property
    def _private_roots(self) -> tuple[Path, ...]:
        return tuple(dict.fromkeys([*self.private, *(p.resolve() for p in self.private)]))

    def check_read(self, real: Path) -> AccessNeeded | None:
        if self._trusted(real) is not None or any(_inside(real, g) for g in self.granted_once):
            return None
        folder = real if real.is_dir() else real.parent
        broad = folder == self.home or folder == Path(folder.anchor) or not _inside(folder, self.home)
        return AccessNeeded(folder=folder, allow_always=not broad)

    def check_write(self, real: Path) -> bool:
        """Raise if writing here is never allowed; return True if it may skip approval."""
        if not _inside(real, self.home) or real == self.home:
            raise PathError("files can only be written inside the home folder")
        if PROTECTED_PARTS & set(real.relative_to(self.home).parts):
            raise PathError("version-control internals cannot be changed")
        return self._auto(real) and not self.runs_code(real)

    def asked_for_code(self, real: Path) -> bool:
        """The folder would apply a change here without asking, but the file runs code by itself:
        the user is asked (the card says why)."""
        return self._auto(real) and self.runs_code(real)

    def _auto(self, real: Path) -> bool:
        trusted = self._trusted(real)
        return trusted is not None and trusted.access == "auto"

    def runs_code(self, real: Path) -> bool:
        """The file is one that runs code when a git or CI event happens (`CODE_RUNNERS`)."""
        parts = real.relative_to(self.home).parts if _inside(real, self.home) else real.parts
        return any(
            parts[i : i + len(runner)] == runner for runner in CODE_RUNNERS for i in range(len(parts) - len(runner) + 1)
        )

    def show(self, real: Path) -> str:
        """How a path is shown to the model and the user."""
        if _inside(real, self.home):
            rest = real.relative_to(self.home)
            return "~" if not rest.parts else f"~/{rest.as_posix()}"
        return str(real)

    def _trusted(self, real: Path) -> Workspace | None:
        matches = [ws for ws in self.trusted if _inside(real, ws.root)]
        return max(matches, key=lambda ws: len(ws.root.parts), default=None)  # the most specific

    def _secret(self, real: Path) -> bool:
        return any(_inside(real, root) for root in self._secret_roots)


def _inside(path: Path, folder: Path) -> bool:
    """`path` is `folder` or inside it. Compared as text (case folded where the system
    folds it): Path.is_relative_to took ~20 µs, and a search checks every file it walks
    against every secret place."""
    inner, outer = os.path.normcase(str(path)), os.path.normcase(str(folder))
    return inner == outer or inner.startswith(outer.rstrip("\\/") + os.sep)
