"""What `git add` would put in a repository that does not belong in one (agent/staging.py): a file that holds a
secret's values, the caches a language writes. Real git repositories in a temporary folder."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from meitapo.agent import staging


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A project as a model leaves it before its first commit: code, a real .env, a cache, and no .gitignore."""
    root = tmp_path / "project"
    (root / "app" / "__pycache__").mkdir(parents=True)
    (root / "app" / "main.py").write_text("print('hi')\n")
    for n in range(3):
        (root / "app" / "__pycache__" / f"main{n}.cpython-312.pyc").write_bytes(b"\0")
    (root / ".env").write_text("DATABASE_URL=postgresql://app:hunter2pw@localhost/db\n")
    (root / ".env.example").write_text("DATABASE_URL=postgresql://app:app@localhost/db\n")
    git(tmp_path, "init", "-q", str(root))
    return root


@pytest.mark.parametrize(
    "command",
    ["git add -A", "git add .", "git add --all", "git add -Av", "git -C . add -A", "cd . && git add -A && git commit -m x"],
)
def test_a_command_that_stages_everything_is_checked(repo: Path, command: str):
    held = staging.keep_out(command, repo)
    assert ".env" in held and "__pycache__" in held and ".gitignore" in held
    assert ".env.example" not in held  # the sample holds no values: it belongs in a repository
    assert "main.py" not in held


def test_what_is_ignored_is_not_held(repo: Path):
    (repo / ".gitignore").write_text(".env\n__pycache__/\n")
    assert staging.keep_out("git add -A", repo) == ""


def test_adding_the_files_one_by_one_is_not_held_unless_it_names_a_secret(repo: Path):
    assert staging.keep_out("git add app/main.py .env.example", repo) == ""
    held = staging.keep_out("git add app/main.py .env", repo)
    assert ".env" in held and "main.py" not in held
    assert ".env.example" not in staging.keep_out("git add .env.example", repo)


def test_other_commands_and_other_folders_are_not_looked_at(repo: Path, tmp_path: Path):
    assert staging.keep_out("git status", repo) == ""
    assert staging.keep_out("git commit -m x", repo) == ""
    assert staging.keep_out("git add -A", tmp_path) == ""  # no repository there: git itself says so
    assert staging.keep_out("echo git add -A", repo) == ""


def test_what_is_held_is_counted_not_listed_in_full(repo: Path):
    for n in range(40):
        (repo / "app" / "__pycache__" / f"extra{n}.pyc").write_bytes(b"\0")
    held = staging.keep_out("git add -A", repo)
    assert "43 files" in held and held.count("extra") == 0 and len(held) < 700


def test_a_folder_the_command_names_is_the_one_looked_at(repo: Path):
    (repo.parent / "other").mkdir()
    assert staging.keep_out("git -C project add -A", repo.parent).count(".env") >= 1
    assert staging.keep_out("cd project && git add -A", repo.parent).count(".env") >= 1
    assert staging.keep_out("git -C other add -A", repo.parent) == ""  # not a repository


def test_a_folder_added_by_name_is_held_for_what_is_in_it(repo: Path):
    held = staging.keep_out("git add app", repo)
    assert "app/__pycache__/" in held and ".env" not in held
