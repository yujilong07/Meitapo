"""What `git add` would put in a repository that does not belong in one (decision 128).

A model that ran `git add -A` before any `.gitignore` committed the project's `.env` and its caches (DeskFlow: the
`.env` was the sample there, since a command sees the sample, but the next project's would be the real file). A
history keeps what was in it: a secret that reaches a commit is out of the user's hands once pushed.

The command is not run: the model is told, as facts, which files would go in and that a `.gitignore` is what names
them. It reads, never writes: git runs through `gitread` (nothing the repository names is run)."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from meitapo import gitread, secretfiles
from meitapo.agent import permissions
from meitapo.agent.guard import subcommand

# Directories (and files) a language or a tool writes while it works: never source.
CACHE_DIRS = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox", ".venv", "venv", "node_modules"})
CACHE_FILES = frozenset({".DS_Store"})
CACHE_SUFFIXES = (".pyc", ".pyo")
LISTED = 5  # names given one by one; a group is counted
_EVERYTHING = {".", "./", "*", ":/", ":(top)"}


def keep_out(command: str, folder: Path) -> str:
    """The note for the model when a command adds to a repository what must stay out of it, or "" when nothing
    is wrong, the command adds nothing, or `folder` is no repository. `folder` is where the command runs."""
    reader: gitread.Reader | None = None
    for words in permissions.commands_in(command) or []:
        name = permissions.program(words[0])
        if name == "cd" and len(words) == 2:
            folder = (folder / Path(words[1]).expanduser()).resolve()
            continue
        if name != "git":
            continue
        sub, rest = subcommand("git", words[1:])
        if sub != "add":
            continue
        where = _folder(folder, words[1:])
        specs, everything = _pathspecs(rest)
        reader = gitread.Reader(where)
        found = _untracked(reader, where, specs, everything)
        if found:
            return _note(found)
    return ""


def _folder(folder: Path, args: list[str]) -> Path:
    """Where `git` works: the folder, or what `-C` names."""
    for at, word in enumerate(args[:-1]):
        if word == "-C":
            return (folder / Path(args[at + 1]).expanduser()).resolve()
    return folder


def _pathspecs(rest: list[str]) -> tuple[list[str], bool]:
    """The paths `git add` was given, and whether it adds everything (-A, --all, `.`)."""
    everything = False
    specs: list[str] = []
    for word in rest:
        if word == "--all" or (word.startswith("-") and not word.startswith("--") and "A" in word):
            everything = True
        elif not word.startswith("-"):
            if word in _EVERYTHING:
                everything = True
            specs.append(word)
    return specs, everything


def _untracked(reader: gitread.Reader, folder: Path, specs: list[str], everything: bool) -> list[str]:
    """The new files the command would stage that do not belong in a repository, as paths from the repository's top."""
    if reader.root is None:
        return []
    try:
        done = reader.run(["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    except (OSError, ValueError):
        return []
    if done.returncode != 0:
        return []
    try:
        inside = folder.resolve().relative_to(reader.root.resolve()).as_posix()
    except ValueError:
        return []
    inside = "" if inside == "." else inside
    chosen = [_join(inside, spec) for spec in specs if spec not in _EVERYTHING]
    paths = [entry[3:] for entry in done.stdout.split("\0") if entry.startswith("?? ")]
    return [
        path
        for path in paths
        if ((everything and (not inside or path.startswith(inside + "/"))) or _covered(path, chosen))
        and _does_not_belong(path)
    ]


def _join(inside: str, spec: str) -> str:
    return PurePosixPath(inside, spec.removeprefix("./")).as_posix().strip("/") if inside else spec.removeprefix("./").strip("/")


def _covered(path: str, chosen: list[str]) -> bool:
    return any(path == spec or path.startswith(spec + "/") for spec in chosen)


def _does_not_belong(path: str) -> bool:
    parts = PurePosixPath(path).parts
    name = parts[-1]
    return (
        secretfiles.holds_values(name)
        or name in CACHE_FILES
        or name.endswith(CACHE_SUFFIXES)
        or any(part in CACHE_DIRS for part in parts[:-1])
    )


def _note(found: list[str]) -> str:
    secrets = [path for path in found if secretfiles.holds_values(PurePosixPath(path).name)]
    caches: dict[str, int] = {}
    for path in found:
        if path in secrets:
            continue
        parts = PurePosixPath(path).parts
        cut = next((n + 1 for n, part in enumerate(parts[:-1]) if part in CACHE_DIRS), 0)
        key = "/".join(parts[:cut]) + "/" if cut else path
        caches[key] = caches.get(key, 0) + 1
    said = [f"`{path}` (holds the values of a secret)" for path in secrets[:LISTED]]
    if len(secrets) > LISTED:
        said.append(f"{len(secrets) - LISTED} more files that hold secrets")
    for key, count in list(caches.items())[:LISTED]:
        said.append(f"{count} files in `{key}`" if key.endswith("/") else f"`{key}` (a cache)")
    if len(caches) > LISTED:
        said.append(f"{len(caches) - LISTED} more places of caches")
    return (
        "[Meitapo] git add was not run: it would put files in the repository that do not belong in one, and no "
        f".gitignore names them: {'; '.join(said)}. Write a .gitignore with these (edit_file or write_file), then "
        "add the files; what holds the values of a secret is never committed."
    )
