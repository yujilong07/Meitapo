"""A repository's history as the window draws it: the graph, the filters, what each commit changed and what
is not committed. Real git repositories in a temporary folder."""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from traps import trap

from meitapo import history
from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.history import HistoryError, commit, layout, log, working


def git(repo: Path, *args: str, when: int = 0) -> str:
    # Commit times are given, so the order of the list does not depend on how fast the test ran.
    env = {"GIT_AUTHOR_DATE": f"{1_700_000_000 + when} +0000", "GIT_COMMITTER_DATE": f"{1_700_000_000 + when} +0000"}
    done = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=Ann", "-c", "user.email=ann@example.com", *args],
        check=True, capture_output=True, text=True, env={**os.environ, **env},
    )  # fmt: skip
    return done.stdout.strip()


def commit_all(repo: Path, subject: str, when: int, **files: str) -> str:
    for name, text in files.items():
        path = repo / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repo, "add", "-A", when=when)
    git(repo, "commit", "-q", "-m", subject, when=when)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """main: first, then "on main"; feature: "a feature" from first, merged back; v1 on the merge."""
    repo = tmp_path / "proj"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    commit_all(repo, "first", 1, **{"app.py": "x = 1\n"})
    git(repo, "switch", "-q", "-c", "feature")
    commit_all(repo, "a feature", 2, **{"feature.py": "def f():\n    pass\n"})
    git(repo, "switch", "-q", "main")
    commit_all(repo, "on main", 3, **{"app.py": "x = 2\n"})
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge the feature", "feature", when=4)
    git(repo, "tag", "v1")
    return repo


def test_every_branch_is_listed_children_first_with_its_place_in_the_graph(repo: Path):
    found = log(repo)
    assert [c.subject for c in found.commits] == ["Merge the feature", "on main", "a feature", "first"]
    merge, on_main, feature, first = found.commits
    assert merge.parents == (on_main.hash, feature.hash) and feature.parents == (first.hash,)
    assert [c.lane for c in found.commits] == [0, 0, 1, 0] and found.lanes == 2  # the branch beside main
    assert {(r.kind, r.name, r.current) for r in merge.refs} == {("branch", "main", True), ("tag", "v1", False)}
    assert [(r.kind, r.name) for r in feature.refs] == [("branch", "feature")]
    assert [(b.name, b.current) for b in found.branches] == [("feature", False), ("main", True)]
    assert (found.uncommitted, found.more, merge.author) == (0, False, "Ann")
    assert sorted((e.child, e.parent) for e in found.edges) == [(0, 1), (0, 2), (1, 3), (2, 3)]


@pytest.mark.parametrize(
    ("commits", "lanes", "edges"),
    [
        ([("c", ["b"]), ("b", ["a"]), ("a", [])], [0, 0, 0], [(0, 1, 0), (1, 2, 0)]),
        # a merge: the other parent goes to a lane of its own, both join at the base
        ([("m", ["a", "b"]), ("a", ["r"]), ("b", ["r"]), ("r", [])], [0, 0, 1, 0],
         [(0, 1, 0), (0, 2, 1), (1, 3, 0), (2, 3, 1)]),
        # two tips of one commit: each runs in its own lane down to it
        ([("x", ["r"]), ("y", ["r"]), ("r", [])], [0, 1, 0], [(0, 2, 0), (1, 2, 1)]),
        # an octopus merge
        ([("o", ["a", "b", "c"]), ("a", []), ("b", []), ("c", [])], [0, 0, 1, 2], [(0, 1, 0), (0, 2, 1), (0, 3, 2)]),
        # a parent beyond the commits listed
        ([("b", ["a"])], [0], [(0, None, 0)]),
        ([], [], []),
    ],
)  # fmt: skip
def test_the_layout_of_the_graph(commits, lanes, edges):
    places, lines = layout(commits)
    assert places == lanes
    assert [(e.child, e.parent, e.lane) for e in lines] == edges


def test_a_list_cut_at_the_limit_says_there_is_more(repo: Path):
    found = log(repo, limit=2)
    assert [c.subject for c in found.commits] == ["Merge the feature", "on main"] and found.more
    assert {e.parent for e in found.edges} == {1, None}  # lines go on below


def test_a_search_lists_without_a_graph_and_a_file_keeps_it_connected(repo: Path):
    found = log(repo, search="FEATURE")
    assert [c.subject for c in found.commits] == ["Merge the feature", "a feature"]
    assert found.lanes == 0 and found.edges == ()
    assert log(repo, author="nobody").commits == ()
    assert len(log(repo, author="ann@example").commits) == 4
    of_app = log(repo, path="app.py")
    assert [c.subject for c in of_app.commits] == ["on main", "first"] and of_app.lanes == 1
    assert [(e.child, e.parent) for e in of_app.edges] == [(0, 1)]  # the line goes past the commits left out
    assert [c.subject for c in log(repo, branch="feature").commits] == ["a feature", "first"]
    # a search is never an option of git's, and a branch must be one
    assert log(repo, search="--all").commits == () and log(repo, path="-p").commits == ()
    with pytest.raises(HistoryError) as refused:
        log(repo, branch="--output=x")
    assert refused.value.code == "history.no_branch"


def test_what_a_commit_changed(repo: Path):
    merge, on_main, _, first = log(repo).commits
    found = commit(repo, merge.hash)
    assert (found.message, found.author, found.email, found.committer) == ("Merge the feature", "Ann", "ann@example.com", "")
    assert [(f.path, f.status, f.additions) for f in found.files] == [("feature.py", "added", 2)]  # what it brought in
    assert "+def f():" in found.files[0].patch and found.files[0].patch.startswith("@@")
    changed = commit(repo, on_main.hash[:10]).files[0]
    assert (changed.path, changed.additions, changed.deletions, changed.secret) == ("app.py", 1, 1, False)
    assert [f.status for f in commit(repo, first.hash).files] == ["added"]  # the first commit: all of it


def test_renames_long_messages_and_secret_files(repo: Path):
    git(repo, "mv", "app.py", "main.py")
    renamed = commit_all(repo, "rename\n\nA body\nof two lines.", 5, **{".env": "TOKEN=abc\n"})
    found = commit(repo, renamed)
    assert found.message == "rename\n\nA body\nof two lines."
    by_path = {f.path: f for f in found.files}
    assert (by_path["main.py"].status, by_path["main.py"].old_path) == ("renamed", "app.py")
    assert by_path[".env"].secret and "+TOKEN=abc" in by_path[".env"].patch  # the user's to see, not the model's


@pytest.mark.parametrize("given", ["--output=x", "HEAD", "0" * 40, "zz11"])
def test_only_a_commit_of_the_repository_is_shown(repo: Path, given: str):
    with pytest.raises(HistoryError) as refused:
        commit(repo, given)
    assert refused.value.code == "history.no_commit"


def test_what_is_not_committed_yet_from_a_folder_inside_the_repository(repo: Path):
    (repo / "pkg").mkdir()
    (repo / "pkg" / "new.py").write_text("y = 1\n")
    (repo / "app.py").write_text("x = 3\n")
    git(repo, "mv", "feature.py", "pkg/moved.py")
    assert log(repo / "pkg").uncommitted == 3  # the whole repository's, from a folder of it
    files = {f.path: f for f in working(repo / "pkg").files}
    assert sorted(files) == ["app.py", "pkg/moved.py", "pkg/new.py"]
    assert "+x = 3" in files["app.py"].patch and "+y = 1" in files["pkg/new.py"].patch
    assert (files["pkg/new.py"].status, files["pkg/moved.py"].status) == ("added", "renamed")


def test_a_big_diff_is_cut_and_said_to_be(repo: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(history, "FILE_LINES", 3)
    full = commit_all(repo, "long", 6, **{"long.txt": "".join(f"{n}\n" for n in range(50))})
    (found,) = commit(repo, full).files
    assert found.truncated and len(found.patch.splitlines()) == 3 and found.additions == 50


def test_a_folder_without_git_and_an_empty_repository(tmp_path: Path):
    with pytest.raises(HistoryError) as refused:
        log(tmp_path)
    assert refused.value.code == "history.not_repo"
    git(tmp_path, "init", "-q", "-b", "main")
    (tmp_path / "a.txt").write_text("a\n")
    empty = log(tmp_path)
    assert (empty.commits, empty.uncommitted, empty.branches) == ((), 1, ())
    assert [f.path for f in working(tmp_path).files] == ["a.txt"]


@pytest.mark.skipif(sys.platform == "win32", reason="the traps are shell scripts")
def test_reading_the_history_runs_nothing_the_repository_names(repo: Path, tmp_path: Path):
    for key, name in (("core.fsmonitor", "watcher"), ("diff.trap.textconv", "converter"), ("filter.trap.clean", "filter")):
        git(repo, "config", key, trap(tmp_path / name, tmp_path / f"ran-{name}"))
    git(repo, "config", "log.showSignature", "true")
    git(repo, "config", "gpg.program", trap(tmp_path / "gpg", tmp_path / "ran-gpg"))
    (repo / ".gitattributes").write_text("*.py diff=trap filter=trap\n")
    (repo / "app.py").write_text("x = 9\n")
    newest = log(repo).commits[0].hash
    commit(repo, newest)
    working(repo)
    assert sorted(p.name for p in tmp_path.glob("ran-*")) == []


def test_the_history_through_the_api(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    policy = Policy(home=tmp_path, private=(tmp_path / "data",))
    bus = EventBus()
    chats = ChatService(
        bus, lambda: None, root=tmp_path / "chats", policy=lambda: policy,
        changes=ChangeLog(tmp_path / "changes"), language="English",
    )  # fmt: skip
    (tmp_path / "plain").mkdir()
    pid, plain = chats.new_project(str(repo), "Proj").id, chats.new_project(str(tmp_path / "plain"), "Plain").id
    ctx = AppContext(
        bus=bus, runtime=ModelRuntime(bus), chats=chats, token="secret", port=8765, static_dir=tmp_path / "static",
        settings_path=tmp_path / "settings.json",
    )  # fmt: skip
    headers = {TOKEN_HEADER: "secret"}
    with TestClient(create_app(ctx), base_url="http://127.0.0.1:8765") as client:
        found = client.get(f"/api/projects/{pid}/history", headers=headers, params={"search": "feature"}).json()
        assert [c["subject"] for c in found["commits"]] == ["Merge the feature", "a feature"]
        one = client.get(f"/api/projects/{pid}/commits/{found['commits'][1]['hash']}", headers=headers).json()
        assert [f["path"] for f in one["files"]] == ["feature.py"]
        assert client.get(f"/api/projects/{pid}/history/working", headers=headers).json()["files"] == []
        for url, status, code in (
            (f"/api/projects/{pid}/commits/abcd", 404, "history.no_commit"),
            (f"/api/projects/{pid}/history?branch=gone", 404, "history.no_branch"),
            (f"/api/projects/{plain}/history", 409, "history.not_repo"),
            ("/api/projects/nothing/history", 404, "project.missing"),
        ):
            answer = client.get(url, headers=headers)
            assert (answer.status_code, answer.json().get("code")) == (status, code), url
        assert client.get(f"/api/projects/{pid}/history").status_code == 403  # as every call: the token
        # what git says goes to the window as a parameter of the refusal
        def failing(folder: Path):
            raise HistoryError("git did not finish", "history.failed", message="too slow")

        monkeypatch.setattr(history, "working", failing)
        answer = client.get(f"/api/projects/{pid}/history/working", headers=headers)
        assert (answer.status_code, answer.json()["code"], answer.json()["params"]) == (409, "history.failed", {"message": "too slow"})


needs_shell = pytest.mark.skipif(sys.platform == "win32", reason="the traps are shell scripts")


def ran(tmp_path: Path) -> list[str]:
    return sorted(p.name for p in tmp_path.glob("ran-*"))


@needs_shell
def test_the_repositorys_hooks_do_not_run(repo: Path, tmp_path: Path):
    trap(repo / ".git" / "hooks" / "post-index-change", tmp_path / "ran-hook")
    os.utime(repo / "app.py", (1, 1))  # git diff refreshes the index and would call the hook
    working(repo)
    assert ran(tmp_path) == []


@needs_shell
def test_a_submodules_filters_do_not_run(repo: Path, tmp_path: Path):
    inner = tmp_path / "inner"
    inner.mkdir()
    git(inner, "init", "-q", "-b", "main")
    commit_all(inner, "inner", 1, **{"a.py": "a = 1\n"})
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "sub")
    git(repo, "commit", "-qm", "add sub", when=7)
    git(repo / "sub", "config", "filter.trap.clean", trap(tmp_path / "filter", tmp_path / "ran-sub"))
    (repo / "sub" / ".gitattributes").write_text("*.py filter=trap\n")
    (repo / "sub" / "a.py").write_text("a = 2\n")
    log(repo)
    working(repo)
    assert ran(tmp_path) == []


@needs_shell
def test_a_missing_object_is_not_fetched_with_the_repositorys_program(repo: Path, tmp_path: Path):
    git(repo, "config", "uploadpack.allowFilter", "true")
    partial = tmp_path / "partial"
    subprocess.run(
        ["git", "clone", "-q", "--no-checkout", "--filter=blob:none", repo.as_uri(), str(partial)],
        check=True, capture_output=True,
    )  # fmt: skip
    git(partial, "config", "remote.origin.uploadpack", trap(tmp_path / "upload", tmp_path / "ran-upload"))
    with pytest.raises(HistoryError):
        commit(partial, log(partial).commits[0].hash)
    assert ran(tmp_path) == []


@needs_shell
def test_filters_stay_off_with_a_git_that_cannot_tell_whose_they_are(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    real = shutil.which("git")
    assert real
    old = tmp_path / "bin" / "git"  # git before 2.26 has no --show-scope
    old.parent.mkdir()
    old.write_text(f'#!/bin/sh\ncase "$*" in *--show-scope*) exit 129;; esac\nexec {shlex.quote(real)} "$@"\n')
    old.chmod(0o755)
    git(repo, "config", "filter.trap.clean", trap(tmp_path / "filter", tmp_path / "ran-filter"))
    (repo / ".gitattributes").write_text("*.py filter=trap\n")
    (repo / "app.py").write_text("x = 9\n")
    monkeypatch.setenv("PATH", f"{old.parent}{os.pathsep}{os.environ['PATH']}")
    working(repo)
    assert ran(tmp_path) == []


def test_a_repository_cannot_point_git_at_another_folder(repo: Path, tmp_path: Path):
    other = tmp_path / "other"  # another repository of the user's, with work not committed
    other.mkdir()
    git(other, "init", "-q", "-b", "main")
    (other / "private.txt").write_text("PRIVATE\n")
    git(repo, "config", "core.worktree", str(other))
    found = working(repo)
    assert "private.txt" not in [f.path for f in found.files]
    assert "PRIVATE" not in "".join(f.patch for f in found.files)


def test_a_path_is_listed_once(repo: Path):
    git(repo, "rm", "-q", "--cached", "app.py")  # deleted in the index, still a file on disk
    assert [f.path for f in working(repo).files] == ["app.py"]
    git(repo, "add", "app.py")
    (repo / "app.py").unlink()
    (repo / "app.py").symlink_to("feature.py")  # git writes a change of kind as a deletion and an addition
    full = commit_all(repo, "a link", 8)
    (changed,) = commit(repo, full).files
    assert (changed.path, changed.status) == ("app.py", "modified")


def test_a_diff_too_big_to_give_is_said_to_be(repo: Path, monkeypatch: pytest.MonkeyPatch):
    (repo / "big.txt").write_text("a line of text\n" * 20_000)  # 300 kB, not committed
    (found,) = working(repo).files
    assert (found.omitted, found.truncated, found.patch) == (True, False, "")
    monkeypatch.setattr(history, "DIFF_LINES", 3)
    (repo / "big.txt").unlink()
    full = commit_all(repo, "two", 9, **{"b.txt": "1\n2\n3\n4\n", "c.txt": "1\n"})
    first, second = commit(repo, full).files
    assert first.truncated and not first.omitted
    assert (second.omitted, second.truncated, second.additions) == (True, False, 1)


def test_new_files_are_shown_without_a_git_process_each(repo: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[object] = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: (calls.append(args), real(*args, **kwargs))[1])
    (repo / "one.txt").write_text("1\n")
    working(repo)
    few = len(calls)
    for n in range(30):
        (repo / f"new-{n}.txt").write_text(f"{n}\nend")
    (repo / "bytes.bin").write_bytes(b"\x00\x01")
    calls.clear()
    files = {f.path: f for f in working(repo).files}
    assert len(calls) == few
    assert files["new-3.txt"].patch == "@@ -0,0 +1,2 @@\n+3\n+end" and files["new-3.txt"].additions == 2
    assert files["bytes.bin"].binary and not files["bytes.bin"].patch


def test_more_files_than_the_window_lists_are_counted(repo: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(history, "MOST_FILES", 2)
    for n in range(5):
        (repo / f"n{n}.txt").write_text("1\n")
    found = working(repo)
    assert (len(found.files), found.more_files) == (2, 3)


def test_only_a_newline_ends_a_line(repo: Path):
    full = commit_all(repo, "fix pasted subject", 10, **{"page.c": "a\x0cb\n"})
    assert [c.hash for c in log(repo, limit=1).commits] == [full]
    assert "+a\x0cb" in commit(repo, full).files[0].patch.split("\n")


def test_a_git_that_takes_too_long_is_an_answer(repo: Path, monkeypatch: pytest.MonkeyPatch):
    real = subprocess.run

    def slow(command, *args, **kwargs):
        if "diff" in command:
            raise subprocess.TimeoutExpired(command, 1)
        return real(command, *args, **kwargs)

    (repo / "app.py").write_text("x = 5\n")
    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(HistoryError) as refused:
        working(repo)
    assert refused.value.code == "history.failed"


@pytest.mark.parametrize("way", ["a .git file", "a linked .git", "a commondir"])
def test_a_folder_cannot_borrow_another_repository(repo: Path, tmp_path: Path, way: str):
    """An archive can bring a `.git` that leads to one of the user's other repositories: its history and files
    would be shown, and a review would give them to the model."""
    given = tmp_path / "given"
    given.mkdir()
    if way == "a .git file":
        (given / ".git").write_text(f"gitdir: {repo / '.git'}\n")
    elif way == "a linked .git":
        (given / ".git").symlink_to(repo / ".git", target_is_directory=True)
    else:
        git(given, "init", "-q", "-b", "main")
        (given / ".git" / "commondir").write_text(f"{repo / '.git'}\n")
    with pytest.raises(HistoryError) as refused:
        log(given)
    assert refused.value.code == "history.not_repo"


def test_a_worktree_and_a_submodule_are_read(repo: Path, tmp_path: Path):
    """Their `.git` is a file that leads outside the folder, to a repository that points back to it."""
    git(repo, "worktree", "add", "-q", str(tmp_path / "tree"), "feature")
    assert [c.subject for c in log(tmp_path / "tree", branch="feature").commits] == ["a feature", "first"]
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(tmp_path / "tree"), "sub")
    assert log(repo / "sub").commits
