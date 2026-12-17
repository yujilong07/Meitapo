"""Files that hold a secret (a key, a token, a login), by their names. One rule for everything that would
publish such a file or give its content to the model: commits, pull requests, reviews, explanations."""

from __future__ import annotations

import fnmatch
from pathlib import PurePosixPath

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
)  # fmt: skip


def is_secret(path: str) -> bool:
    """The file's name is one that holds a secret."""
    name = PurePosixPath(path).name.lower()
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in _NOT_SECRET):
        return False
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in _SECRET_NAMES)
