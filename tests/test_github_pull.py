"""The git side of a pull request (github/pull.py) and the service that uses it (decision 98), with
real git in scratch repositories: a bare repository stands in for GitHub (the remote's address is a
github.com one, pushes are sent to the scratch repository), and gh is a fake that records its calls.
No network."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from meitapo.agent.changes import ChangeLog, view
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatService, Message, ToolCall
from meitapo.app.events import EventBus
from meitapo.app.github import GithubService
from meitapo.app.pulls import PullWatcher
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.errors import Refusal
from meitapo.github import cli, pull

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

REMOTE_URL = "https://github.com/owner/repo.git"
PULL_URL = "https://github.com/owner/repo/pull/7"


def sh(folder: Path, *args: str, check: bool = True) -> str:
    done = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True, check=check)
    return done.stdout


@pytest.fixture(autouse=True)
def isolated_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """The machine's own git config (a signing key, hooks) must not reach these repositories."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/dev/null")
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_AUTHOR_NAME", "")
    monkeypatch.delenv("GIT_AUTHOR_NAME")


@pytest.fixture
def remote(tmp_path: Path) -> Path:
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(bare)], check=True)
    return bare


def make_repo(work: Path, remote: Path) -> Path:
    """A work folder on `main` with a commit pushed to the remote; `origin` reads as a github.com address."""
    work.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True)
    sh(work, "config", "user.name", "Test User")
    sh(work, "config", "user.email", "test@example.org")
    (work / "app.py").write_text("print('one')\n")
    (work / "notes.txt").write_text("notes\n")
    sh(work, "add", ".")
    sh(work, "commit", "-q", "-m", "first")
    sh(work, "remote", "add", "origin", REMOTE_URL)
    sh(work, "config", f"url.{remote}.pushInsteadOf", REMOTE_URL)  # pushes go to the scratch remote
    sh(work, "push", "-q", "origin", "main")
    sh(work, "remote", "set-head", "origin", "main")
    return work


@pytest.fixture
def repo(tmp_path: Path, remote: Path) -> Path:
    return make_repo(tmp_path / "work", remote)


class Gh:
    """gh as the service sees it: its version, its login, and what a pull request is told."""

    def __init__(self, *, logged_in: bool = True, pull_error: str = "") -> None:
        self.logged_in = logged_in
        self.pull_error = pull_error
        self.pulls: list[tuple[list[str], str]] = []
        self.view: dict = {}  # what `pr view` says once a test sets it (decision 99)
        self.merges: list[list[str]] = []

    def __call__(self, argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        if argv[0] == "git":
            return cli.run(argv, stdin, timeout)  # the real git
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, "gh version 2.107.0 (fake)\n", "")
        if argv[1:] == ["auth", "status"]:
            return subprocess.CompletedProcess(argv, 0 if self.logged_in else 1, "", "")
        if argv[1:3] == ["pr", "view"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps(self.view), "")
        if argv[1:3] == ["pr", "merge"]:
            self.merges.append(list(argv))
            self.view = self.view | {"state": "MERGED"}
            return subprocess.CompletedProcess(argv, 0, "", "")
        self.pulls.append((list(argv), stdin))
        if self.pull_error:
            return subprocess.CompletedProcess(argv, 1, "", self.pull_error)
        return subprocess.CompletedProcess(argv, 0, PULL_URL + "\n", "")


@pytest.fixture(autouse=True)
def system_gh(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/usr/bin/gh" if name == "gh" else None)


def service(gh: Gh | None = None) -> tuple[GithubService, Gh]:
    gh = gh or Gh()
    return GithubService(runner=gh), gh


# -- names -------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["meitapo/fix-cart", "feature_1", "a.b-c/d", "v1.2.3", "x" * 100])
def test_a_branch_name_git_can_keep_is_accepted(name: str):
    assert pull.check_branch(name) == name


@pytest.mark.parametrize(
    "name",
    ["", " ", "-rf", "a..b", "a b", "a~1", "a^", "a:b", "a?", "a*", "a[", "a\\b", "/a", "a/", "a//b", ".hidden", "a/.b",
     "x.lock", "a/x.lock", "end.", "x" * 101, "ünï", "--upload-pack=x", "HEAD@{1}"],
)
def test_a_branch_name_git_could_not_keep_or_could_take_for_an_option_is_refused(name: str):
    with pytest.raises(Refusal) as refused:
        pull.check_branch(name)
    assert refused.value.code == "github.bad_branch"


def test_a_suggested_branch_is_the_title_as_a_name_and_is_numbered_past_the_taken_ones():
    assert pull.slug("Fix the cart page!") == "meitapo/fix-the-cart-page"
    assert pull.slug("Fix the cart page!", ["meitapo/fix-the-cart-page"]) == "meitapo/fix-the-cart-page-2"
    assert pull.slug("Fix the cart page!", ["meitapo/fix-the-cart-page", "meitapo/fix-the-cart-page-2"]).endswith("-3")
    assert pull.slug("Виправити кошик") == "meitapo/changes"  # no ascii letters: a name that is still one
    assert len(pull.slug("word " * 40)) <= len(pull.BRANCH_PREFIX) + 40
    pull.check_branch(pull.slug("!!! ??? ###"))


@pytest.mark.parametrize(
    ("path", "secret"),
    [(".env", True), (".env.local", True), ("config/.env.production", True), ("server.pem", True), ("deploy.key", True),
     ("id_rsa", True), ("id_ed25519", True), (".npmrc", True), ("credentials.json", True), ("secrets.yml", True),
     ("prod.env", True), ("config/production.env", True), (".ENV", True), ("Secrets.yaml", True), ("server.KEY", True),
     (".envrc", True), ("service-account.json", True), ("Service_Account-prod.json", True),
     ("serviceAccountKey.json", True), ("firebase-service-account.json", True), ("shop-firebase-adminsdk-x1.json", True),
     (".env.example", False), (".env.production.example", False), ("example.env", False), ("prod.env.sample", False), ("vite-env.d.ts", False),
     ("id_ed25519.pub", False), ("app.py", False), ("keyboard.py", False), ("README.md", False)],
)  # fmt: skip
def test_a_file_that_holds_a_secret_is_known_by_its_name(path: str, secret: bool):
    assert pull.is_secret(path) is secret


# -- reading the repository ----------------------------------------------------------------------


def test_the_changed_files_are_new_modified_and_deleted_ones_with_secrets_marked(repo: Path):
    (repo / "app.py").write_text("print('two')\n")
    (repo / "notes.txt").unlink()
    (repo / "pkg").mkdir()
    (repo / "pkg" / "new.py").write_text("x = 1\n")
    (repo / ".env").write_text("KEY=1\n")
    found = {c.path: c for c in pull.changed_files(repo, cli.run)}
    assert {p: (c.state, c.secret) for p, c in found.items()} == {
        "app.py": ("modified", False), "notes.txt": ("deleted", False), "pkg/new.py": ("new", False), ".env": ("new", True),
    }


def test_a_rename_is_a_deleted_and_a_new_file(repo: Path):
    sh(repo, "mv", "notes.txt", "memo.txt")
    found = {c.path: c.state for c in pull.changed_files(repo, cli.run)}
    assert found == {"notes.txt": "deleted", "memo.txt": "new"}


def test_only_the_files_inside_the_projects_folder_are_listed(repo: Path):
    (repo / "sub").mkdir()
    (repo / "sub" / "in.py").write_text("x\n")
    (repo / "out.py").write_text("x\n")
    assert [c.path for c in pull.changed_files(repo / "sub", cli.run)] == ["sub/in.py"]


def test_git_is_quoted_by_the_line_that_says_why_not_the_last_one():
    advice = "fatal: 'x' does not appear to be a git repository\nfatal: Could not read from remote repository.\n\nPlease make sure you have the correct access rights\nand the repository exists.\n"
    assert pull._reason(advice) == "fatal: 'x' does not appear to be a git repository"
    assert pull._reason("something odd\nhappened here") == "happened here"  # nothing marked: the last line
    assert pull._reason("") == ""
    assert len(pull._reason("fatal: " + "x" * 1000)) == pull.DETAIL_LENGTH


def test_a_symlink_that_leads_out_of_the_folder_is_not_listed(repo: Path, tmp_path: Path):
    (tmp_path / "elsewhere.txt").write_text("x\n")
    (repo / "sub").mkdir()
    (repo / "sub" / "link").symlink_to(tmp_path / "elsewhere.txt")
    assert pull.changed_files(repo / "sub", cli.run) == []


def test_a_merge_that_is_not_finished_is_a_refusal(repo: Path):
    sh(repo, "switch", "-q", "-c", "other")
    (repo / "app.py").write_text("print('other')\n")
    sh(repo, "commit", "-qam", "other")
    sh(repo, "switch", "-q", "main")
    (repo / "app.py").write_text("print('main')\n")
    sh(repo, "commit", "-qam", "main")
    sh(repo, "merge", "other", check=False)
    with pytest.raises(Refusal) as refused:
        pull.changed_files(repo, cli.run)
    assert refused.value.code == "github.unmerged"


def test_a_folder_outside_any_repository_is_refused(tmp_path: Path):
    (tmp_path / "plain").mkdir()
    with pytest.raises(Refusal) as refused:
        pull.top_of(tmp_path / "plain", cli.run)
    assert refused.value.code == "github.not_repo"


def test_the_base_is_the_remotes_default_branch(repo: Path):
    assert pull.default_base(repo, cli.run) == "main"
    sh(repo, "branch", "-m", "trunk")
    sh(repo, "update-ref", "refs/remotes/origin/trunk", "HEAD")
    sh(repo, "remote", "set-head", "origin", "trunk")
    assert pull.default_base(repo, cli.run) == "trunk"


def test_the_diff_the_model_reads_has_the_change_the_new_files_and_a_limit(repo: Path):
    (repo / "app.py").write_text("print('two')\n")
    (repo / "fresh.py").write_text("x = 1\n")
    text = pull.diff_text(repo, ["app.py", "fresh.py"], cli.run)
    assert "-print('one')" in text and "+print('two')" in text and "New files:\n- fresh.py" in text
    assert pull.diff_text(repo, ["app.py"], cli.run, limit=30).endswith("[...cut]")
    assert pull.diff_text(repo, [], cli.run) == ""


def test_the_model_never_reads_a_secret_files_content(repo: Path):
    (repo / ".env").write_text("API_KEY=old\n")
    sh(repo, "add", "-f", ".env")
    sh(repo, "commit", "-qm", "settings")
    (repo / ".env").write_text("API_KEY=hunter2\n")
    (repo / "app.py").write_text("print('two')\n")
    text = pull.diff_text(repo, [".env", "app.py"], cli.run)
    assert "+print('two')" in text and "hunter2" not in text
    assert "print" not in pull.diff_text(repo, [".env"], cli.run)  # nothing else in its place
    sh(repo, "commit", "-qam", "two")  # committed by hand, on a branch the draft is then written from
    text = pull.branch_diff(repo, "main", cli.run)
    assert "+print('two')" in text and "hunter2" not in text and "API_KEY" not in text


@pytest.mark.parametrize("branch", [False, True], ids=["not committed", "committed"])
def test_a_diff_program_of_the_users_does_not_get_round_it(repo: Path, tmp_path: Path, branch: bool):
    """With `diff.external` git prints what the program says, with no file headers to know a secret by."""
    program = tmp_path / "show-new"
    program.write_text('#!/bin/sh\ncat "$5"\n')
    program.chmod(0o755)
    sh(repo, "config", "diff.external", str(program))
    (repo / ".env").write_text("API_KEY=hunter2\n")
    sh(repo, "add", "-f", ".env")
    (repo / "app.py").write_text("print('two')\n")
    if branch:
        sh(repo, "commit", "-qam", "two")
        text = pull.branch_diff(repo, "main", cli.run)
    else:
        text = pull.diff_text(repo, [".env", "app.py"], cli.run)
    assert "+print('two')" in text and "hunter2" not in text


# -- changing it ----------------------------------------------------------------------------------


def test_the_work_is_one_commit_of_the_chosen_files_on_a_new_branch_and_the_rest_is_left(repo: Path):
    (repo / "app.py").write_text("print('two')\n")
    (repo / "mine.py").write_text("keep = 1\n")  # the user's own, not chosen
    (repo / "new.py").write_text("x = 1\n")
    done = pull.open_branch(repo, "meitapo/two", ["app.py", "new.py"], "Say two\n\nBody\n", cli.run)
    assert done.branch == "meitapo/two" and done.previous == "main"
    assert sh(repo, "branch", "--show-current").strip() == "meitapo/two"  # the user stays on it
    assert sh(repo, "show", "--name-only", "--format=%s", "HEAD").split() == ["Say", "two", "app.py", "new.py"]
    assert sh(repo, "log", "-1", "--format=%B").startswith("Say two\n\nBody")
    assert sh(repo, "status", "--porcelain").strip() == "?? mine.py"  # their file is still theirs and untouched
    assert (repo / "mine.py").read_text() == "keep = 1\n"
    assert sh(repo, "rev-parse", "main") == sh(repo, "rev-parse", "HEAD~1")  # main did not move


def test_a_deleted_file_is_committed_as_deleted(repo: Path):
    (repo / "notes.txt").unlink()
    pull.open_branch(repo, "meitapo/drop", ["notes.txt"], "Drop notes\n", cli.run)
    assert sh(repo, "show", "--name-status", "--format=", "HEAD").split() == ["D", "notes.txt"]


def test_a_file_whose_name_is_a_pattern_is_that_file_and_never_a_pattern(repo: Path):
    (repo / "a*b.txt").write_text("star\n")
    (repo / "axb.txt").write_text("other\n")
    pull.open_branch(repo, "meitapo/star", ["a*b.txt"], "Star\n", cli.run)
    assert sh(repo, "show", "--name-only", "--format=", "HEAD").split() == ["a*b.txt"]
    assert "axb.txt" in sh(repo, "status", "--porcelain")


def test_a_branch_that_exists_is_refused_before_anything_changes(repo: Path):
    sh(repo, "branch", "taken")
    (repo / "app.py").write_text("print('two')\n")
    with pytest.raises(Refusal) as refused:
        pull.open_branch(repo, "taken", ["app.py"], "x\n", cli.run)
    assert refused.value.code == "github.branch_exists" and refused.value.params == {"branch": "taken"}
    assert sh(repo, "branch", "--show-current").strip() == "main"
    assert sh(repo, "status", "--porcelain").strip() == "M app.py"


def test_a_commit_that_fails_leaves_the_user_where_they_were_with_nothing_staged_and_no_branch(repo: Path):
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'lint says no' >&2\nexit 1\n")
    hook.chmod(0o755)
    (repo / "app.py").write_text("print('two')\n")
    (repo / "new.py").write_text("x = 1\n")
    with pytest.raises(Refusal) as refused:
        pull.open_branch(repo, "meitapo/two", ["app.py", "new.py"], "x\n", cli.run)
    assert refused.value.code == "github.git_failed" and "lint says no" in refused.value.params["detail"]
    assert sh(repo, "branch", "--show-current").strip() == "main"
    assert sh(repo, "branch", "--list", "meitapo/two").strip() == ""  # the branch is gone
    assert sh(repo, "status", "--porcelain").splitlines() == [" M app.py", "?? new.py"]  # nothing staged, files as they were
    assert (repo / "app.py").read_text() == "print('two')\n"


def test_a_detached_head_is_returned_to_when_the_commit_fails(repo: Path):
    sh(repo, "switch", "-q", "--detach", "HEAD")
    start = sh(repo, "rev-parse", "HEAD")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    (repo / "app.py").write_text("print('two')\n")
    with pytest.raises(Refusal):
        pull.open_branch(repo, "meitapo/two", ["app.py"], "x\n", cli.run)
    assert sh(repo, "branch", "--show-current").strip() == "" and sh(repo, "rev-parse", "HEAD") == start


def test_git_that_does_not_know_who_commits_is_refused_before_the_branch_is_made(repo: Path):
    sh(repo, "config", "--unset", "user.email")
    with pytest.raises(Refusal) as refused:
        pull.check_identity(repo, cli.run)
    assert refused.value.code == "github.no_identity"


def test_the_push_puts_the_branch_on_the_remote_with_its_upstream(repo: Path, remote: Path):
    (repo / "app.py").write_text("print('two')\n")
    pull.open_branch(repo, "meitapo/two", ["app.py"], "Say two\n", cli.run)
    pull.push(repo, "meitapo/two", cli.run)
    assert subprocess.run(["git", "-C", str(remote), "log", "-1", "--format=%s", "meitapo/two"], capture_output=True, text=True).stdout.strip() == "Say two"
    assert sh(repo, "rev-parse", "--abbrev-ref", "meitapo/two@{upstream}").strip() == "origin/meitapo/two"
    assert pull.ahead(repo, "main", cli.run) == 1


def test_a_push_that_fails_keeps_the_commit_on_its_branch_and_names_the_branch(repo: Path, remote: Path):
    (repo / "app.py").write_text("print('two')\n")
    pull.open_branch(repo, "meitapo/two", ["app.py"], "Say two\n", cli.run)
    remote.rename(remote.with_name("gone.git"))  # GitHub cannot be reached
    with pytest.raises(Refusal) as refused:
        pull.push(repo, "meitapo/two", cli.run)
    assert refused.value.code == "github.push_failed" and refused.value.params["branch"] == "meitapo/two"
    assert "does not appear to be a git repository" in refused.value.params["detail"]  # why, not the last line of git's advice
    assert sh(repo, "branch", "--show-current").strip() == "meitapo/two"  # nothing is switched or deleted
    assert sh(repo, "log", "-1", "--format=%s").strip() == "Say two"


# -- the service ----------------------------------------------------------------------------------


def test_the_state_ticks_the_files_the_work_changed_and_names_a_branch_for_it(repo: Path):
    (repo / "app.py").write_text("print('two')\n")
    (repo / "mine.py").write_text("keep = 1\n")
    (repo / ".env").write_text("K=1\n")
    state = service()[0].pull_state(repo, [repo / "app.py"], "Say two")
    assert (state.current, state.base, state.branch, state.resume) == ("main", "main", "meitapo/say-two", False)
    assert {f.path: f.selected for f in state.files} == {"app.py": True, "mine.py": False, ".env": False}
    assert next(f for f in state.files if f.path == ".env").secret


def test_with_nothing_said_about_the_work_every_file_but_a_secret_is_ticked(repo: Path):
    (repo / "app.py").write_text("print('two')\n")
    (repo / ".env").write_text("K=1\n")
    state = service()[0].pull_state(repo, [], "x")
    assert {f.path: f.selected for f in state.files} == {"app.py": True, ".env": False}


def test_a_secret_the_work_wrote_is_listed_and_never_ticked(repo: Path):
    (repo / ".env").write_text("K=1\n")
    state = service()[0].pull_state(repo, [repo / ".env"], "x")
    assert [(f.path, f.selected, f.secret) for f in state.files] == [(".env", False, True)]


def test_a_pull_request_is_a_branch_a_commit_a_push_and_gh_told_all_of_it(repo: Path, remote: Path):
    (repo / "app.py").write_text("print('two')\n")
    (repo / "mine.py").write_text("keep = 1\n")
    svc, gh = service()
    made = svc.create_pull(repo, "meitapo/two", "main", ["app.py"], "Say two", "Prints two.\n")
    assert (made.url, made.number, made.branch) == (PULL_URL, 7, "meitapo/two")
    argv, stdin = gh.pulls[0]
    assert argv[1:] == ["pr", "create", "--repo=owner/repo", "--base=main", "--head=meitapo/two", "--title=Say two", "--body-file=-"]
    assert stdin == "Prints two.\n"  # the body on stdin, never an argument
    assert subprocess.run(["git", "-C", str(remote), "show", "--name-only", "--format=%s", "meitapo/two"], capture_output=True, text=True).stdout.split() == ["Say", "two", "app.py"]
    assert sh(repo, "status", "--porcelain").strip() == "?? mine.py"


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"title": "  "}, "github.title_empty"),
        ({"title": "t" * 300}, "github.title_long"),
        ({"body": "b" * 70000}, "github.body_long"),
        ({"branch": "--upload-pack=x"}, "github.bad_branch"),
        ({"base": "a b"}, "github.bad_branch"),
        ({"files": []}, "github.no_changes"),
        ({"files": ["nothing-changed.py"]}, "github.bad_file"),
        ({"files": ["../outside.py"]}, "github.bad_file"),
        ({"files": [".env"]}, "github.secret_file"),
        ({"files": ["app.py", ".env"]}, "github.secret_file"),
    ],
)
def test_what_can_be_refused_is_refused_before_anything_changes(repo: Path, kwargs: dict, code: str):
    (repo / "app.py").write_text("print('two')\n")
    (repo / ".env").write_text("K=1\n")
    args = {"branch": "meitapo/two", "base": "main", "files": ["app.py"], "title": "Say two", "body": "b"} | kwargs
    svc, gh = service()
    with pytest.raises(Refusal) as refused:
        svc.create_pull(repo, **args)
    assert refused.value.code == code
    assert sh(repo, "branch", "--list").split() == ["*", "main"] and gh.pulls == []  # no branch, no pull request
    assert sh(repo, "status", "--porcelain").splitlines() == [" M app.py", "?? .env"]


def test_a_gh_that_is_not_logged_in_is_refused_before_the_branch_is_made(repo: Path):
    (repo / "app.py").write_text("print('two')\n")
    svc, gh = service(Gh(logged_in=False))
    with pytest.raises(Refusal) as refused:
        svc.create_pull(repo, "meitapo/two", "main", ["app.py"], "t", "b")
    assert refused.value.code == "github.not_logged_in" and sh(repo, "branch", "--list").split() == ["*", "main"]


def test_a_folder_with_no_github_remote_is_refused(repo: Path):
    sh(repo, "remote", "set-url", "origin", "https://example.org/x/y.git")
    (repo / "app.py").write_text("print('two')\n")
    with pytest.raises(Refusal) as refused:
        service()[0].create_pull(repo, "meitapo/two", "main", ["app.py"], "t", "b")
    assert refused.value.code == "github.no_remote" and sh(repo, "branch", "--list").split() == ["*", "main"]


def test_a_failed_push_is_carried_on_from_by_the_same_request_without_a_second_commit(repo: Path, remote: Path):
    (repo / "app.py").write_text("print('two')\n")
    svc, gh = service()
    remote.rename(remote.with_name("gone.git"))  # the first push cannot go
    with pytest.raises(Refusal) as refused:
        svc.create_pull(repo, "meitapo/two", "main", ["app.py"], "Say two", "b")
    assert refused.value.code == "github.push_failed" and gh.pulls == []
    state = svc.pull_state(repo, [repo / "app.py"], "Say two")  # the work is committed: nothing left to tick, one commit to send
    assert state.resume and state.branch == "meitapo/two" and not any(f.selected for f in state.files)
    remote.with_name("gone.git").rename(remote)  # it can be reached again
    made = svc.create_pull(repo, "meitapo/two", "main", [], "Say two", "b")  # the same branch, no files: go on
    assert made.url == PULL_URL and len(gh.pulls) == 1
    assert sh(repo, "rev-list", "--count", "main..HEAD").strip() == "1"  # still one commit


def test_the_same_sheet_pressed_again_after_a_failed_push_carries_on_with_its_files(repo: Path, remote: Path):
    """The sheet still names the branch and the files: its files are committed now, so it is the same request."""
    (repo / "app.py").write_text("print('two')\n")
    svc, gh = service()
    remote.rename(remote.with_name("gone.git"))
    with pytest.raises(Refusal):
        svc.create_pull(repo, "meitapo/two", "main", ["app.py"], "Say two", "b")
    remote.with_name("gone.git").rename(remote)
    made = svc.create_pull(repo, "meitapo/two", "main", ["app.py"], "Say two", "b")
    assert made.url == PULL_URL and len(gh.pulls) == 1
    assert sh(repo, "rev-list", "--count", "main..HEAD").strip() == "1"


def test_a_branch_that_is_checked_out_with_files_chosen_is_not_committed_onto(repo: Path):
    sh(repo, "switch", "-q", "-c", "meitapo/two")
    (repo / "app.py").write_text("print('two')\n")
    with pytest.raises(Refusal) as refused:
        service()[0].create_pull(repo, "meitapo/two", "main", ["app.py"], "t", "b")
    assert refused.value.code == "github.branch_exists"


def test_a_branch_with_nothing_the_base_lacks_is_not_pushed(repo: Path):
    sh(repo, "switch", "-q", "-c", "meitapo/empty")
    sh(repo, "branch", "-u", "origin/main", check=False)
    with pytest.raises(Refusal) as refused:
        service()[0].create_pull(repo, "meitapo/empty", "main", [], "t", "b")
    assert refused.value.code == "github.no_changes"


def test_a_pull_request_that_already_exists_is_returned_as_made(repo: Path):
    (repo / "app.py").write_text("print('two')\n")
    exists = f'a pull request for branch "meitapo/two" into branch "main" already exists:\n{PULL_URL}\n'
    made = service(Gh(pull_error=exists))[0].create_pull(repo, "meitapo/two", "main", ["app.py"], "t", "b")
    assert made.url == PULL_URL


def test_gh_failing_to_open_the_pull_request_says_what_it_said_and_keeps_the_pushed_branch(repo: Path, remote: Path):
    (repo / "app.py").write_text("print('two')\n")
    svc = service(Gh(pull_error="GraphQL: no permission to create a pull request"))[0]
    with pytest.raises(Refusal) as refused:
        svc.create_pull(repo, "meitapo/two", "main", ["app.py"], "t", "b")
    assert refused.value.code == "github.failed" and "no permission" in refused.value.params["detail"]
    assert "meitapo/two" in sh(remote, "branch", "--list")  # pushed: the branch is there for a retry


# -- the API: a draft from a task, and the pull request on approval --------------------------------

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
HEADERS = {TOKEN_HEADER: "secret"}


@pytest.fixture
def api(tmp_path: Path, remote: Path, monkeypatch: pytest.MonkeyPatch):
    """The API over a project that is a real git repository, a model that answers a draft (and records
    what it was asked), a fake gh, and a task whose chat changed `app.py`."""
    home = tmp_path / "home"
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    shop = make_repo(home / "shop", remote)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    asked: list[dict] = []

    def model(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        form = json.dumps({"title": "Print two", "body": f"Prints two. Edited {home}/shop/app.py."})
        return httpx.Response(200, json={"choices": [{"message": {"content": form}, "finish_reason": "stop"}]})

    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    chats = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
        policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
    )  # fmt: skip
    project = chats.new_project(str(shop), "Shop")
    feature = chats.new_feature(project.id, "Two", "Print two instead of one.")
    task = chats.tasks.add(feature.chat_id, "Print two instead of one", False)
    chat = chats.get(feature.chat_id)
    made = chats.changes.propose(chat.id, shop / "app.py", "~/shop/app.py", "print('two')\n")
    done = chats.changes.apply(made.id)
    chat.messages.append(Message(role="assistant", content="Done.", tool_calls=[
        ToolCall(id="c1", name="write_file", status="done", change=view(done)),
    ]))  # fmt: skip
    (shop / "mine.py").write_text("keep = 1\n")  # the user's own file, not the task's
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><html><head><title>Meitapo</title></head></html>")
    gh = Gh()
    ctx = AppContext(
        bus=EventBus(), runtime=ModelRuntime(EventBus()), chats=chats, token="secret", port=PORT, static_dir=static,
        settings_path=tmp_path / "settings.json", github=GithubService(runner=gh),
        pulls=PullWatcher(tmp_path / "pulls.json", program=lambda: "/usr/bin/gh", runner=gh, interval=0.0),
    )  # fmt: skip
    return ctx, project.id, task.id, feature.id, shop, gh, asked


def test_a_task_becomes_a_draft_with_its_files_ticked_and_nothing_is_changed(api):
    ctx, pid, task_id, _, shop, gh, asked = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        draft = client.post(f"/api/tasks/{task_id}/pull/draft", headers=HEADERS)
    assert draft.status_code == 200
    got = draft.json()
    assert got["title"] == "Print two" and got["body"] == "Prints two. Edited ~/shop/app.py."  # the home path is a tilde
    assert (got["repo"], got["repo_code"], got["scope"]) == ("owner/repo", "", f"/projects/{pid}")
    assert (got["current"], got["base"], got["branch"], got["resume"]) == ("main", "main", "meitapo/print-two", False)
    assert {f["path"]: f["selected"] for f in got["files"]} == {"app.py": True, "mine.py": False}
    sent = asked[0]["messages"][1]["content"]
    assert "Print two instead of one" in sent and "- app.py" in sent and "+print('two')" in sent  # the request, the files, the diff
    assert "mine.py" not in sent  # a file nobody chose is not described
    assert sh(shop, "branch", "--list").split() == ["*", "main"] and gh.pulls == []  # a draft changes nothing


def test_a_feature_becomes_the_same_draft(api):
    ctx, pid, _, feature_id, *_ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        draft = client.post(f"/api/features/{feature_id}/pull/draft", headers=HEADERS)
    assert draft.status_code == 200 and {f["path"]: f["selected"] for f in draft.json()["files"]}["app.py"]


def test_the_approved_sheet_makes_the_branch_the_commit_the_push_and_the_pull_request(api, remote: Path):
    ctx, pid, _, _, shop, gh, _ = api
    body = {"title": "Print two", "body": "Prints two.", "branch": "meitapo/print-two", "base": "main", "files": ["app.py"]}
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        made = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=body)
    assert made.status_code == 200
    head = sh(shop, "rev-parse", "refs/heads/meitapo/print-two").strip()
    assert made.json() == {
        "url": PULL_URL, "number": 7, "branch": "meitapo/print-two", "repo": "owner/repo", "head": head,
        "installed": None, "watch": None,
    }  # fmt: skip
    assert ctx.pulls.views() == []  # nothing is merged by Meitapo unless the sheet said so
    assert subprocess.run(["git", "-C", str(remote), "show", "--name-only", "--format=%s", "meitapo/print-two"], capture_output=True, text=True).stdout.split() == ["Print", "two", "app.py"]
    assert gh.pulls[0][0][1:3] == ["pr", "create"] and sh(shop, "status", "--porcelain").strip() == "?? mine.py"


@pytest.mark.parametrize(
    ("change", "status", "code"),
    [
        ({"branch": "a b"}, 422, "github.bad_branch"),
        ({"files": [".env"]}, 422, "github.secret_file"),
        ({"files": ["ghost.py"]}, 422, "github.bad_file"),
        ({"files": []}, 422, "github.no_changes"),
        ({"title": ""}, 422, "github.title_empty"),
        ({"branch": "main"}, 409, "github.branch_exists"),
    ],
)
def test_what_cannot_work_is_refused_with_its_code_and_the_right_status(api, change: dict, status: int, code: str):
    ctx, pid, _, _, shop, gh, _ = api
    (shop / ".env").write_text("K=1\n")
    body = {"title": "Print two", "body": "b", "branch": "meitapo/print-two", "base": "main", "files": ["app.py"]} | change
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=body)
    assert refused.status_code == status and refused.json()["code"] == code
    assert gh.pulls == [] and sh(shop, "branch", "--list").split() == ["*", "main"]


def test_a_push_that_cannot_go_is_a_bad_gateway_that_names_the_branch(api, remote: Path):
    ctx, pid, _, _, shop, gh, _ = api
    remote.rename(remote.with_name("gone.git"))
    body = {"title": "Print two", "body": "b", "branch": "meitapo/print-two", "base": "main", "files": ["app.py"]}
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=body)
    assert refused.status_code == 502 and refused.json()["code"] == "github.push_failed"
    assert refused.json()["params"]["branch"] == "meitapo/print-two" and gh.pulls == []
    assert sh(shop, "branch", "--show-current").strip() == "meitapo/print-two"  # the commit is kept, where the user is


def test_a_missing_task_and_a_project_that_is_gone_are_not_found(api):
    ctx, pid, *_ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        assert client.post("/api/tasks/nope/pull/draft", headers=HEADERS).status_code == 404
        gone = client.post("/api/projects/nope/pulls", headers=HEADERS, json={"title": "t", "body": "", "branch": "b", "base": "main"})
    assert gone.status_code == 404


def test_every_pull_route_needs_the_session_token(api):
    ctx, pid, task_id, feature_id, *_ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        for path in (f"/api/tasks/{task_id}/pull/draft", f"/api/features/{feature_id}/pull/draft"):
            assert client.post(path).status_code in (401, 403)
        assert client.post(f"/api/projects/{pid}/pulls", json={"title": "t", "body": "", "branch": "b", "base": "main"}).status_code in (401, 403)


# -- merging it once it is ready (decision 99) -------------------------------------------------------

SHEET = {"title": "Print two", "body": "Prints two.", "branch": "meitapo/print-two", "base": "main", "files": ["app.py"]}


def green(head: str) -> dict:
    return {
        "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "reviewDecision": "",
        "headRefOid": head, "statusCheckRollup": [{"__typename": "CheckRun", "name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}],
    }  # fmt: skip


def test_a_ticked_sheet_makes_the_pull_request_and_watches_it_for_its_pushed_commit(api):
    ctx, pid, _, _, shop, gh, _ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        made = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=SHEET | {"auto_merge": True, "merge_method": "rebase"})
        assert made.status_code == 200
        head = sh(shop, "rev-parse", "refs/heads/meitapo/print-two").strip()
        watch = made.json()["watch"]
        assert (watch["state"], watch["head"], watch["method"], watch["repo"], watch["number"], watch["url"]) == (
            "watching", head, "rebase", "owner/repo", 7, PULL_URL,
        )  # fmt: skip
        assert (watch["branch"], watch["base"], watch["title"]) == ("meitapo/print-two", "main", "Print two") and "failures" not in watch
        assert client.get("/api/pulls", headers=HEADERS).json() == {"pulls": [watch]}
        assert client.get("/api/state", headers=HEADERS).json()["pulls"] == [watch]
    assert gh.merges == []  # watching is not merging


def test_a_pull_request_that_failed_is_not_watched(api):
    ctx, pid, _, _, shop, gh, _ = api
    gh.pull_error = "GraphQL: something went wrong"
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        failed = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=SHEET | {"auto_merge": True})
    assert failed.status_code == 502 and ctx.pulls.views() == []


def test_auto_merge_without_a_watcher_is_refused_before_anything_is_made(api):
    ctx, pid, _, _, shop, gh, _ = api
    ctx.pulls = None
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=SHEET | {"auto_merge": True})
    assert refused.status_code == 404 and refused.json()["code"] == "github.not_ready"
    assert sh(shop, "branch", "--list").split() == ["*", "main"] and gh.pulls == []


@pytest.mark.parametrize("method", ["fast-forward", "--admin", ""])
def test_a_merge_method_that_is_not_one_is_refused_by_the_request_itself(api, method: str):
    ctx, pid, _, _, shop, gh, _ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=SHEET | {"auto_merge": True, "merge_method": method})
    assert refused.status_code == 422 and gh.pulls == [] and sh(shop, "branch", "--list").split() == ["*", "main"]


def test_the_user_merges_stops_and_removes_a_watched_pull_request(api):
    ctx, pid, _, _, shop, gh, _ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        first = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=SHEET | {"auto_merge": True}).json()["watch"]
        gh.view = green(first["head"])
        merged = client.post(f"/api/pulls/{first['id']}/merge", headers=HEADERS)
        assert merged.status_code == 200 and merged.json()["state"] == "merged"
        assert gh.merges == [["/usr/bin/gh", "pr", "merge", "7", "--repo=owner/repo", "--squash", f"--match-head-commit={first['head']}"]]
        assert client.post(f"/api/pulls/{first['id']}/merge", headers=HEADERS).status_code == 409  # over: not merged twice
        assert client.delete(f"/api/pulls/{first['id']}", headers=HEADERS).json() == {"ok": True}
        assert client.get("/api/pulls", headers=HEADERS).json() == {"pulls": []}
        assert client.post("/api/pulls/nope/stop", headers=HEADERS).status_code == 404
        assert client.post("/api/pulls/nope/merge", headers=HEADERS).status_code == 404
        assert client.delete("/api/pulls/nope", headers=HEADERS).status_code == 404


def test_a_watch_that_is_stopped_stays_listed_and_one_that_is_watched_is_not_removed(api):
    ctx, pid, _, _, shop, gh, _ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        watch = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=SHEET | {"auto_merge": True}).json()["watch"]
        assert client.delete(f"/api/pulls/{watch['id']}", headers=HEADERS).status_code == 409
        assert client.post(f"/api/pulls/{watch['id']}/stop", headers=HEADERS).json()["state"] == "stopped"
        assert client.get("/api/pulls", headers=HEADERS).json()["pulls"][0]["state"] == "stopped"
        ctx.pulls.tick()
    assert gh.merges == []


def test_a_head_that_is_not_the_approved_one_is_not_merged_by_the_user_either(api):
    ctx, pid, _, _, shop, gh, _ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        watch = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=SHEET | {"auto_merge": True}).json()["watch"]
        gh.view = green("f" * 40)  # someone pushed to the branch
        refused = client.post(f"/api/pulls/{watch['id']}/merge", headers=HEADERS)
    assert refused.status_code == 409 and refused.json()["code"] == "github.pull_not_ready" and gh.merges == []


def test_every_watch_route_needs_the_session_token(api):
    ctx, *_ = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        assert client.get("/api/pulls").status_code in (401, 403)
        assert client.post("/api/pulls/x/merge").status_code in (401, 403)
        assert client.post("/api/pulls/x/stop").status_code in (401, 403)
        assert client.delete("/api/pulls/x").status_code in (401, 403)


# -- fixes from the second review (decision 99) ------------------------------------------------------


def test_a_project_that_is_a_folder_of_a_bigger_repository_can_make_its_pull_request(repo: Path, remote: Path):
    """The listed paths are relative to the repository's top, and git is run in the project's folder: a path
    such as sub/in.py must still reach git as that file, for the diff, the commit and the undo."""
    (repo / "sub").mkdir()
    (repo / "sub" / "in.py").write_text("one = 1\n")
    sh(repo, "add", ".")
    sh(repo, "commit", "-q", "-m", "sub")
    sh(repo, "push", "-q", "origin", "main")
    (repo / "sub" / "in.py").write_text("one = 2\n")
    (repo / "outside.py").write_text("x = 1\n")  # in the repository, not in the project's folder
    folder = repo / "sub"
    assert "one = 2" in pull.diff_text(folder, ["sub/in.py"], cli.run)
    svc, gh = service()
    made = svc.create_pull(folder, "meitapo/sub", "main", ["sub/in.py"], "Two", "Body")
    assert made.branch == "meitapo/sub" and len(gh.pulls) == 1
    shown = subprocess.run(["git", "-C", str(remote), "show", "--name-only", "--format=%s", "meitapo/sub"], capture_output=True, text=True).stdout
    assert shown.split() == ["Two", "sub/in.py"]
    assert sh(repo, "status", "--porcelain").strip() == "?? outside.py"


def refusing_hook(repo: Path) -> None:
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\necho 'lint says no' >&2\nexit 1\n")
    hook.chmod(0o755)


def test_what_the_user_had_staged_in_a_chosen_file_is_staged_again_when_the_commit_fails(repo: Path):
    (repo / "app.py").write_text("print('staged')\n")
    sh(repo, "add", "app.py")  # the user staged this version...
    (repo / "app.py").write_text("print('later')\n")  # ...and went on editing
    (repo / "mine.py").write_text("keep = 1\n")
    sh(repo, "add", "mine.py")  # and staged a file the pull request does not take
    refusing_hook(repo)
    with pytest.raises(Refusal):
        pull.open_branch(repo, "meitapo/two", ["app.py"], "x\n", cli.run)
    assert sh(repo, "branch", "--show-current").strip() == "main" and sh(repo, "branch", "--list", "meitapo/two").strip() == ""
    assert sh(repo, "status", "--porcelain").splitlines() == ["MM app.py", "A  mine.py"]  # staged and unstaged, as they were
    assert "print('staged')" in sh(repo, "diff", "--cached", "app.py") and "print('later')" in sh(repo, "diff", "app.py")
    assert (repo / "app.py").read_text() == "print('later')\n"


def test_a_new_file_the_user_had_staged_stays_staged_and_one_they_had_not_is_not_when_the_commit_fails(repo: Path):
    (repo / "staged_new.py").write_text("a = 1\n")
    sh(repo, "add", "staged_new.py")
    (repo / "plain_new.py").write_text("b = 1\n")
    refusing_hook(repo)
    with pytest.raises(Refusal):
        pull.open_branch(repo, "meitapo/two", ["staged_new.py", "plain_new.py"], "x\n", cli.run)
    assert sh(repo, "status", "--porcelain").splitlines() == ["A  staged_new.py", "?? plain_new.py"]


def test_the_undo_also_works_from_a_folder_of_a_bigger_repository(repo: Path):
    (repo / "sub").mkdir()
    (repo / "sub" / "in.py").write_text("one = 1\n")
    sh(repo, "add", ".")
    sh(repo, "commit", "-q", "-m", "sub")
    (repo / "sub" / "in.py").write_text("one = 2\n")
    refusing_hook(repo)
    with pytest.raises(Refusal):
        pull.open_branch(repo / "sub", "meitapo/two", ["sub/in.py"], "x\n", cli.run)
    assert sh(repo, "status", "--porcelain").strip() == "M sub/in.py" and sh(repo, "branch", "--show-current").strip() == "main"


def test_a_program_started_for_gh_or_git_has_no_terminal_to_ask_on_and_the_users_ssh_setup_is_left_alone(monkeypatch: pytest.MonkeyPatch):
    """ssh would wait on /dev/tty for a passphrase: the program runs in a session of its own, so it cannot.
    Nothing replaces the user's ssh command (GIT_SSH_COMMAND beats a project's core.sshCommand and GIT_SSH)."""
    import sys

    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    monkeypatch.setenv("GIT_SSH", "/usr/local/bin/my-ssh")
    code = "import os, json; print(json.dumps({'leader': os.getsid(0) == os.getpid(), 'ssh_command': os.environ.get('GIT_SSH_COMMAND'), 'ssh': os.environ.get('GIT_SSH'), 'prompt': os.environ.get('GIT_TERMINAL_PROMPT')}))"
    done = cli.run([sys.executable, "-c", code], "", 20)
    seen = json.loads(done.stdout)
    assert seen == {"leader": True, "ssh_command": None, "ssh": "/usr/local/bin/my-ssh", "prompt": "0"}


def test_a_project_ssh_command_is_the_one_git_uses_through_the_apps_runner(repo: Path, tmp_path: Path):
    """The measured case: a project's own `core.sshCommand` is what git runs for an ssh remote."""
    marker = tmp_path / "used"
    script = tmp_path / "ssh.sh"
    script.write_text(f"#!/bin/sh\necho used >> {marker}\nexit 1\n")
    script.chmod(0o755)
    sh(repo, "config", "core.sshCommand", str(script))
    sh(repo, "remote", "set-url", "origin", "ssh://git@example.invalid/x.git")
    cli.run(["git", "-C", str(repo), "ls-remote", "origin"], "", 20)
    assert marker.exists()


def test_a_pull_request_that_was_made_but_could_not_be_watched_still_answers_with_its_address(api):
    ctx, pid, _, _, shop, gh, _ = api

    def broken(**kwargs):
        raise Refusal("cannot watch", "github.failed")

    ctx.pulls.watch = broken
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        made = client.post(f"/api/projects/{pid}/pulls", headers=HEADERS, json=SHEET | {"auto_merge": True})
    assert made.status_code == 200
    assert (made.json()["url"], made.json()["watch"]) == (PULL_URL, None) and len(gh.pulls) == 1
