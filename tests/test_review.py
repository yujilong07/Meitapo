from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from traps import trap

from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app.events import EventBus
from meitapo.review.checks import run_checks
from meitapo.review.diff import parse_diff, without_secrets
from meitapo.review.service import ReviewService
from meitapo.review.source import SourceError, Target, diff_text, repo_root

DIFF = """diff --git a/app.py b/app.py
index 1111111..2222222 100644
--- a/app.py
+++ b/app.py
@@ -1,3 +1,4 @@
 import os
-x = 1
+x = 2
+y = eval(input())
 print(x)
diff --git a/package-lock.json b/package-lock.json
--- a/package-lock.json
+++ b/package-lock.json
@@ -1 +1 @@
-{}
+{"a": 1}
diff --git a/logo.png b/logo.png
Binary files a/logo.png and b/logo.png differ
"""


def test_diffs_are_split_into_files_with_line_numbers():
    app, lock, logo = parse_diff(DIFF)
    assert (app.path, app.additions, app.deletions, app.skip_reason()) == ("app.py", 2, 1, None)
    assert app.numbered().splitlines() == [
        "@@ -1,3 +1,4 @@",
        "   1   import os",
        "     - x = 1",
        "   2 + x = 2",
        "   3 + y = eval(input())",
        "   4   print(x)",
    ]
    assert lock.skip_reason() == "generated" and logo.skip_reason() == "binary"


# --- git ----------------------------------------------------------------------------------


def git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "home" / "proj"
    repo.mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.com")
    git(repo, "config", "user.name", "T")
    (repo / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "first")
    return repo


def test_working_changes_include_new_files(repo: Path):
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "new.py").write_text("print('new')\n")
    files = {f.path: f for f in parse_diff(diff_text(repo, Target(mode="working")))}
    assert files["calc.py"].status == "modified" and files["calc.py"].additions == 1
    assert files["new.py"].status == "added"
    assert repo_root(repo / "sub" if (repo / "sub").exists() else repo) == repo.resolve()



def test_file_names_are_read_as_they_are(repo: Path):
    """Names git quotes (non-ASCII, a tab, a quote) or splits badly (" b/" inside) are
    the real names, so a finding and a fix point at the file that exists."""
    names = ["звіт.py", "my b/x.py", 'say "hi".py', "tab\there.py"]
    for name in names:
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x = 1\n")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "names")
    for name in names[1:]:
        (repo / name).write_text("x = 2\n")
    git(repo, "mv", "звіт.py", "звіт 2.py")  # a rename with no other change
    (repo / "нове.py").write_text("y = 1\n")
    found = {f.path for f in parse_diff(diff_text(repo, Target(mode="working")))}
    assert found == {"звіт 2.py", "my b/x.py", 'say "hi".py', "tab\there.py", "нове.py"}
    quoted = parse_diff('diff --git "a/\\320\\267.py" "b/\\320\\267.py"\nnew file mode 100644\n')
    assert quoted[0].path == "з.py"


@pytest.mark.parametrize("setting", ["diff.mnemonicPrefix", "diff.noprefix"])
def test_file_names_do_not_depend_on_the_users_diff_prefixes(repo: Path, setting: str):
    git(repo, "config", setting, "true")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    assert [f.path for f in parse_diff(diff_text(repo, Target(mode="working")))] == ["calc.py"]

def test_branches_and_commits(repo: Path):
    git(repo, "switch", "-q", "-c", "feature")
    (repo / "calc.py").write_text("def add(a, b):\n    return b + a\n")
    git(repo, "commit", "-qam", "swap")
    assert parse_diff(diff_text(repo, Target(mode="branch")))[0].path == "calc.py"  # against main
    assert parse_diff(diff_text(repo, Target(mode="commit")))[0].additions == 1  # the last commit


@pytest.mark.skipif(sys.platform == "win32", reason="the traps are shell scripts")
@pytest.mark.parametrize("mode", ["working", "branch", "commit"])
def test_reading_a_repositorys_changes_runs_nothing_it_names(repo: Path, tmp_path: Path, mode: str):
    """A repository that came with its .git (an archive, a shared folder) may name programs in its config that
    git runs while it shows a diff: a file watcher, a text converter, a filter."""
    git(repo, "switch", "-q", "-c", "work")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    git(repo, "commit", "-q", "-am", "second")
    (repo / "calc.py").write_text("def add(a, b):\n    return a * b\n")
    ran = tmp_path / "ran"
    for key, name in (("core.fsmonitor", "watcher"), ("diff.trap.textconv", "converter"), ("filter.trap.clean", "filter")):
        git(repo, "config", key, trap(tmp_path / name, ran.with_name(f"ran-{name}")))
    git(repo, "config", "filter.trap.required", "true")
    (repo / ".gitattributes").write_text("*.py diff=trap filter=trap\n")
    text = diff_text(repo_root(repo), Target(mode=mode, base="main" if mode == "branch" else None))
    assert sorted(p.name for p in tmp_path.glob("ran-*")) == []
    assert "return a" in text  # and the changes are still shown


@pytest.mark.skipif(sys.platform == "win32", reason="the trap is a shell script")
def test_the_checks_do_not_run_a_linter_the_repository_brings(repo: Path, tmp_path: Path):
    for folder in (".venv", "venv"):
        trap(repo / folder / "bin" / "ruff", tmp_path / "ran")
    run_checks(repo_root(repo), ["calc.py"])
    assert not (tmp_path / "ran").exists()


def test_each_new_file_costs_one_git_process(repo: Path, monkeypatch: pytest.MonkeyPatch):
    calls: list[object] = []
    real = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: (calls.append(args), real(*args, **kwargs))[1])
    diff_text(repo, Target())
    without = len(calls)
    for n in range(10):
        (repo / f"extra-{n}.py").write_text("x = 1\n")
    calls.clear()
    diff_text(repo, Target())
    assert len(calls) == without + 10


def test_not_a_repository(tmp_path: Path):
    with pytest.raises(SourceError, match="git repository"):
        repo_root(tmp_path)


def test_classic_python_mistakes_are_found_without_a_model(repo: Path):
    (repo / "bad.py").write_text(
        "def add_item(item, items=[]):\n    items.append(item)\n    return items\n\n"
        "def ask():\n    try:\n        return eval(input())\n    except:\n        return None\n"
    )
    found = [(f.line, f.severity, f.title) for f in run_checks(repo, ["bad.py"]) if f.source == "python"]
    assert found == [
        (1, "bug", "Mutable default argument in add_item()"),
        (7, "security", "eval() runs arbitrary code"),
        (8, "bug", "Bare except:"),
    ]


def test_unsound_fixes_are_dropped():
    from meitapo.review.service import _fix_is_sound

    code = "def f(x):\n    return x + 1\n"
    assert _fix_is_sound("a.py", code, "x + 1", "x + 2")
    assert not _fix_is_sound("a.py", code, "x + 3", "x")  # not in the file
    assert not _fix_is_sound("a.py", code, "return x + 1", "return (x +")  # would not compile
    assert not _fix_is_sound("a.py", code, "", "y")
    assert not _fix_is_sound("a.py", code, "return x + 1", "return x + 1  # fixed!")  # a comment is not a fix


def test_python_syntax_errors_are_found_without_a_model(repo: Path):
    (repo / "broken.py").write_text("def f(:\n    pass\n")
    found = run_checks(repo, ["broken.py", "calc.py"])
    assert [(f.path, f.severity, f.source) for f in found if f.source == "python"] == [("broken.py", "bug", "python")]


# --- the review service -------------------------------------------------------------------------


VERDICT = {
    "summary": "Changes add() to subtract, which breaks it.",
    "findings": [
        {
            "severity": "bug",
            "line": 2,
            "title": "add() subtracts",
            "explanation": "The name promises addition; callers will get wrong results.",
            "old_code": "return a - b",
            "new_code": "return a + b",
        }
    ],
}


def service(repo: Path, tmp_path: Path, requests: list) -> ReviewService:
    def model(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        reply = VERDICT if "Diff:" in body["messages"][-1]["content"] else {"overview": "One bug."}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})

    home = repo.parent
    return ReviewService(
        EventBus(),
        lambda: "http://model",
        policy=lambda: Policy(home=home),
        changes=ChangeLog(tmp_path / "changes"),
        root=tmp_path / "reviews",
        language="Ukrainian",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
    )


def run_review(svc: ReviewService, folder: str):
    async def scenario():
        review = svc.start(folder, Target(mode="working"))
        await asyncio.wait_for(svc._tasks[review.id], 5)
        return review

    return asyncio.run(scenario())


def test_a_review_explains_finds_and_fixes(repo: Path, tmp_path: Path):
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    requests: list = []
    svc = service(repo, tmp_path, requests)
    review = run_review(svc, "~/proj")

    assert review.status == "done" and review.repo == "~/proj"
    file = review.files[0]
    assert file.state == "done" and file.summary.startswith("Changes add()")
    finding = file.findings[0]
    assert (finding.severity, finding.line, finding.source) == ("bug", 2, "model")
    first = requests[0]
    assert first["response_format"]["type"] == "json_schema"  # the answer's shape is enforced
    assert "Ukrainian" in first["messages"][0]["content"] and "   2 + " in first["messages"][1]["content"]

    change = svc.propose_fix(review.id, finding.id)
    assert change.status == "pending" and (repo / "calc.py").read_text().endswith("a - b\n")  # not yet
    svc.decide_fix(review.id, finding.id, approve=True)
    assert (repo / "calc.py").read_text().endswith("a + b\n")
    svc.undo_fix(review.id, finding.id)
    assert (repo / "calc.py").read_text().endswith("a - b\n")

    reloaded = ReviewService(EventBus(), lambda: None, lambda: Policy(home=repo.parent), ChangeLog(tmp_path / "changes"), root=tmp_path / "reviews")
    assert reloaded.get(review.id).files[0].findings[0].change.status == "undone"



@pytest.mark.parametrize("answer", ["[1, 2]", '{"summary": "x", "findings": ["a bug"]}', '{"findings": {"a": 1}}', '"text"'])
def test_an_answer_of_the_wrong_shape_never_leaves_a_review_running(repo: Path, tmp_path: Path, answer: str):
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    svc = service(repo, tmp_path, [])
    svc._client_factory = lambda: httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"choices": [{"message": {"content": answer}}]})
    ))  # fmt: skip
    review = run_review(svc, "~/proj")
    assert review.status == "done"
    assert all(f.state in ("done", "error") for f in review.files)
    # A file that failed says why as a code the interface has words for, the detail kept.
    assert all(f.error_code == "review.bad_answer" and f.error for f in review.files if f.state == "error")

def test_a_diff_it_cannot_tell_the_files_of_is_not_given_at_all():
    assert without_secrets("API_KEY=hunter2\n") == ""
    assert without_secrets(DIFF) == DIFF


@pytest.mark.parametrize("renamed", [False, True], ids=["changed", "renamed away"])
def test_a_secret_files_content_never_reaches_the_model(repo: Path, tmp_path: Path, renamed: bool):
    (repo / ".env").write_text("API_KEY=hunter2\nA=1\nB=2\n")
    git(repo, "add", "-f", ".env")
    git(repo, "commit", "-qm", "settings")
    if renamed:  # the old name says what it holds
        git(repo, "mv", ".env", "settings.txt")
    (repo / ("settings.txt" if renamed else ".env")).write_text("API_KEY=hunter2\nA=1\nB=3\n")
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    requests: list = []
    review = run_review(service(repo, tmp_path, requests), "~/proj")
    assert review.status == "done" and "hunter2" not in json.dumps(requests)
    held_back = "settings.txt" if renamed else ".env"
    assert {f.path: f.skipped for f in review.files} == {"calc.py": None, held_back: "secret"}


def test_a_stale_fix_is_refused(repo: Path, tmp_path: Path):
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    svc = service(repo, tmp_path, [])
    review = run_review(svc, "~/proj")
    (repo / "calc.py").write_text("def add(a, b):\n    return a * b\n")  # edited meanwhile
    with pytest.raises(SourceError, match="no longer matches"):
        svc.propose_fix(review.id, review.files[0].findings[0].id)


def test_nothing_to_review(repo: Path, tmp_path: Path):
    with pytest.raises(SourceError, match="no changes"):
        service(repo, tmp_path, []).start("~/proj", Target())


def test_a_base_that_looks_like_an_option_is_refused(repo: Path, tmp_path: Path):
    """`--output=FILE` as the base made `git show` write that file."""
    target = tmp_path / "written.txt"
    for mode in ("commit", "branch"):
        with pytest.raises(SourceError, match="not a branch or commit"):
            diff_text(repo, Target(mode=mode, base=f"--output={target}"))
    assert not target.exists()


def test_a_fix_goes_through_the_policy_like_any_write(repo: Path, tmp_path: Path):
    """The fix's file was the repo path joined by hand: a symlink was written through, and
    the secret and private checks were skipped; a file that is not UTF-8 gave a 500."""
    (repo / "calc.py").write_text("def add(a, b):\n    return a - b\n")
    svc = service(repo, tmp_path, [])
    review = run_review(svc, "~/proj")
    finding = review.files[0].findings[0]
    secret = repo.parent / ".ssh" / "calc.py"
    secret.parent.mkdir()
    secret.write_text("def add(a, b):\n    return a - b\n")
    (repo / "calc.py").unlink()
    (repo / "calc.py").symlink_to(secret)
    with pytest.raises(SourceError, match="private credentials"):
        svc.propose_fix(review.id, finding.id)
    (repo / "calc.py").unlink()
    (repo / "calc.py").write_bytes(b"def add(a, b):\n    return a - b  # \xff\n")
    with pytest.raises(SourceError):
        svc.propose_fix(review.id, finding.id)
