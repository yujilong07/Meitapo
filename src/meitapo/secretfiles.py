"""Files that hold a secret (a key, a token, a login), by their names. One rule for everything that would
publish such a file or give its content to the model: commits, pull requests, reviews, explanations."""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path, PurePosixPath

# Compared in lower case: `.ENV` holds what `.env` does, and some filesystems do not tell them apart.
# (`.env.example` and its like are the shape of a secret file, not a secret.)
_SECRET_NAMES = (
    ".env", ".env.*", "*.env", ".envrc", "*.pem", "*.key", "*.p12", "*.pfx", "*.keystore", "id_rsa*", "id_dsa*",
    "id_ecdsa*", "id_ed25519*", ".npmrc", ".pypirc", ".netrc", ".git-credentials", "credentials", "credentials.*",
    "secrets.*", "*.secret", "*.secrets", "*service-account*.json", "*service_account*.json", "*serviceaccount*.json",
    "*-firebase-adminsdk-*.json",
)  # fmt: skip
_NOT_SECRET = (
    ".env.example", ".env.sample", ".env.template", ".env.dist", "example.env", "sample.env", "template.env",
    "*.env.example", "*.env.sample", "*.env.template", "*.env.dist", "*.pub",
    ".env.*.example", ".env.*.sample", ".env.*.template", ".env.*.dist",  # `.env.production.example`
)  # fmt: skip


def is_secret(path: str) -> bool:
    """The file's name is one that holds a secret."""
    name = PurePosixPath(path).name.lower()
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in _NOT_SECRET):
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in _SECRET_NAMES)


# Source code and documents named like a secret (`credentials.py`, `secrets.go`) hold code, not values.
_SOURCE_SUFFIXES = frozenset(
    (".py", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".rs", ".java", ".kt", ".rb", ".php", ".cs",
     ".c", ".h", ".cpp", ".hpp", ".swift", ".scala", ".md", ".rst")
)  # fmt: skip
_SAMPLE_SUFFIXES = ("example", "sample", "template", "dist")


def holds_values(path: str | Path) -> bool:
    """The file is one that holds the values of a secret (`.env`, a key, a login), by its name and not source code:
    what the model never sees (decision 119). `is_secret` is wider (a commit is refused for `credentials.py` too)."""
    name = PurePosixPath(os.fspath(path)).name
    return is_secret(name) and PurePosixPath(name.lower()).suffix not in _SOURCE_SUFFIXES


def sample_name(path: str | Path) -> str:
    """The usual name of the sample of this secret file: `.env.example` for a `.env`, else `<name>.example`."""
    name = PurePosixPath(os.fspath(path)).name
    if name.lower().startswith(".env"):
        return ".env.example"
    return "example.env" if name.lower().endswith(".env") else f"{name}.example"


def sample_for(path: Path) -> Path | None:
    """The sample beside a secret file: the same file with no values (`.env.example`, `.env.production.example`,
    `example.env`), or None. A command and a trial run get it in place of the file."""
    name, lower = path.name, path.name.lower()
    names = [f"{name}.{suffix}" for suffix in _SAMPLE_SUFFIXES]
    if lower.startswith(".env"):
        names += [f".env.{suffix}" for suffix in _SAMPLE_SUFFIXES]
    if lower.endswith(".env"):
        names += [f"{suffix}.env" for suffix in _SAMPLE_SUFFIXES]
    for candidate in names:
        found = path.with_name(candidate)
        if candidate != name and not holds_values(found) and found.is_file():
            return found
    return None
