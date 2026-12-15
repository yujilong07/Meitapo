"""A GitHub issue drafted from a task: the model's form, the task it comes from, and the routes
that draft it and create it on approval. No network, no real gh."""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from meitapo.agent import issue_draft, structured
from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatError, ChatService
from meitapo.app.events import EventBus
from meitapo.app.github import GithubService
from meitapo.app.projects import ProjectError
from meitapo.errors import Refusal
from meitapo.review.service import FileReview, Finding, Review, ReviewService
from meitapo.review.source import Target
from meitapo.app.runtime import ModelRuntime
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
HEADERS = {TOKEN_HEADER: "secret"}
URL = "https://github.com/owner/repo/issues/7"


def form(title: str, body: str) -> str:
    return json.dumps({"title": title, "body": body}, ensure_ascii=False)


def reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})


def test_the_form_becomes_a_one_line_title_and_a_body():
    draft = issue_draft.parse(form("  Fix   the\nlogin  ", "\n## Steps\n- one\n"))
    assert draft == issue_draft.Draft("Fix the login", "## Steps\n- one")


def test_the_home_folder_is_written_as_a_tilde_so_the_path_does_not_reach_github():
    draft = issue_draft.parse(form("Fix /home/ann/shop", "Edit /home/ann/shop/cart.py"), home="/home/ann")
    assert draft == issue_draft.Draft("Fix ~/shop", "Edit ~/shop/cart.py")


def test_only_the_whole_home_folder_is_written_as_a_tilde():
    text = "/home/ann/shop and /home/annie/notes and /home/ann.bak/x and (/home/ann)"
    assert issue_draft.scrub(text, "/home/ann") == "~/shop and /home/annie/notes and /home/ann.bak/x and (~)"


def test_the_home_folder_ending_a_sentence_or_a_clause_is_still_scrubbed():
    """The path was left whole when a full stop or a comma came right after it."""
    text = "Saved to /home/ann. Then /home/ann, and /home/ann- and /home/ann; but /home/ann-x and /home/ann.d/y stay"
    assert issue_draft.scrub(text, "/home/ann") == "Saved to ~. Then ~, and ~- and ~; but /home/ann-x and /home/ann.d/y stay"


def test_a_root_home_is_not_scrubbed_everywhere():
    assert issue_draft.scrub("/usr/bin/gh", "/") == "/usr/bin/gh"


@pytest.mark.parametrize("text", ["не JSON", "[]", form("   ", "body")])
def test_a_draft_without_a_title_is_no_draft(text: str):
    with pytest.raises(structured.StructuredError):
        issue_draft.parse(text)


def test_the_title_and_the_body_are_held_to_github_limits():
    draft = issue_draft.parse(form("t" * 400, "b" * 70000))
    assert (len(draft.title), len(draft.body)) == (256, 65536)


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "shop").mkdir(parents=True)
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def service(tmp_path: Path, home: Path, *, base_url: str | None = "http://model", answer: str = "") -> ChatService:
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    return ChatService(
        EventBus(), lambda: base_url, root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda request: reply(answer))),
        policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
    )  # fmt: skip


def task_in_project(chats: ChatService, home: Path, request: str = "Add a cart page"):
    project = chats.new_project(str(home / "shop"), "Shop")
    feature = chats.new_feature(project.id, "Cart", "")
    return project.id, chats.tasks.add(feature.chat_id, request, False)


def test_derive_asks_for_a_title_and_body_from_the_request_only():
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return reply(form("Add a cart page", "Show the cart."))


    async def ask() -> issue_draft.Draft:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await issue_draft.derive(client, "http://model", "Add a cart page", home="")

    assert asyncio.run(ask()) == issue_draft.Draft("Add a cart page", "Show the cart.")
    sent = seen[0]
    assert sent["messages"][1]["content"] == "Request:\nAdd a cart page"
    assert sent["response_format"]["json_schema"]["schema"] == issue_draft.SCHEMA


def test_a_task_becomes_a_draft_with_its_project_and_nothing_is_created(tmp_path: Path, home: Path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    chats = service(tmp_path, home, answer=form("Cart page", f"Ask {home}/shop for it."))
    pid, task = task_in_project(chats, home)
    project_id, draft = asyncio.run(chats.draft_issue(task.id))
    assert project_id == pid
    assert draft == issue_draft.Draft("Cart page", "Ask ~/shop for it.")


def test_a_task_outside_a_project_is_refused(tmp_path: Path, home: Path):
    chats = service(tmp_path, home)
    loose = chats.tasks.add(chats.create().id, "A loose request", False)
    with pytest.raises(ChatError) as refused:
        asyncio.run(chats.draft_issue(loose.id))
    assert refused.value.code == "github.no_project"


def test_a_missing_task_and_a_model_that_is_not_running_are_refused(tmp_path: Path, home: Path):
    chats = service(tmp_path, home, base_url=None)
    _, task = task_in_project(chats, home)
    with pytest.raises(ChatError) as no_model:
        asyncio.run(chats.draft_issue(task.id))
    assert no_model.value.code == "model.not_ready"
    with pytest.raises(ChatError) as missing:
        asyncio.run(chats.draft_issue("nope"))
    assert missing.value.code == "task.missing"


def test_a_draft_the_model_cannot_give_is_refused_with_its_reason(tmp_path: Path, home: Path):
    chats = service(tmp_path, home, answer="I cannot do that")
    _, task = task_in_project(chats, home)
    with pytest.raises(ChatError) as refused:
        asyncio.run(chats.draft_issue(task.id))
    assert refused.value.code == "github.draft_failed"


def fake_gh(remote: str | None = "git@github.com:owner/repo.git", logged_in: bool = True):
    def runner(argv: list[str], stdin: str, timeout: float) -> subprocess.CompletedProcess[str]:
        def answer(code: int, out: str = "") -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(args=argv, returncode=code, stdout=out, stderr="")

        if argv[0] == "git":
            return answer(0, remote + "\n") if remote else answer(2)
        if argv[1:] == ["auth", "status"]:
            return answer(0 if logged_in else 1)
        if argv[1:] == ["--version"]:
            return answer(0, "gh version 2.107.0 (x)\n")
        return answer(0, URL + "\n")

    return runner


@pytest.fixture
def api(tmp_path: Path, home: Path, monkeypatch):
    """The API with a model answer, a fake gh on the system, and a project with a task."""
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    chats = service(tmp_path, home, answer=form("Cart page", "Show the cart."))
    pid, task = task_in_project(chats, home)
    bus = EventBus()
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><html><head><title>Meitapo</title></head></html>")
    github = GithubService(runner=fake_gh(), root=tmp_path / "tools", platform=("linux", "amd64"))
    ctx = AppContext(
        bus=bus, runtime=ModelRuntime(bus), chats=chats, token="secret", port=PORT, static_dir=static,
        settings_path=tmp_path / "settings.json", github=github,
    )  # fmt: skip
    return ctx, pid, task.id


def test_the_draft_and_the_creation_go_through_the_api(api):
    ctx, pid, task_id = api
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        status = client.get("/api/github/status", headers=HEADERS).json()
        assert (status["available"], status["source"], status["logged_in"]) == (True, "system", True)

        draft = client.post(f"/api/tasks/{task_id}/issue/draft", headers=HEADERS)
        assert draft.status_code == 200
        assert draft.json() == {"title": "Cart page", "body": "Show the cart.", "repo": "owner/repo", "repo_code": "", "scope": f"/projects/{pid}"}

        made = client.post(f"/api/projects/{pid}/issues", headers=HEADERS, json={"title": "Cart page", "body": "Show the cart."})
        assert made.status_code == 200
        assert made.json() == {"url": URL, "installed": None}


def test_a_draft_comes_even_without_a_github_remote_and_says_why(api):
    """A Jira issue needs no repository: the draft is still there, with the reason and no repository."""
    ctx, pid, task_id = api
    ctx.github = GithubService(runner=fake_gh(remote=None), root=Path("tools"), platform=("linux", "amd64"))
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        draft = client.post(f"/api/tasks/{task_id}/issue/draft", headers=HEADERS)
    assert draft.status_code == 200
    assert draft.json() == {
        "title": "Cart page", "body": "Show the cart.", "repo": "", "repo_code": "github.no_remote", "scope": f"/projects/{pid}",
    }  # fmt: skip


def test_creating_without_a_github_remote_is_refused_with_its_code(api):
    ctx, pid, _ = api
    ctx.github = GithubService(runner=fake_gh(remote=None), root=Path("tools"), platform=("linux", "amd64"))
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.post(f"/api/projects/{pid}/issues", headers=HEADERS, json={"title": "T", "body": ""})
    assert refused.status_code == 409
    assert refused.json()["code"] == "github.no_remote"


def test_a_login_that_gh_lacks_is_refused_before_the_issue_is_made(api):
    ctx, pid, _ = api
    ctx.github = GithubService(runner=fake_gh(logged_in=False), root=Path("tools"), platform=("linux", "amd64"))
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.post(f"/api/projects/{pid}/issues", headers=HEADERS, json={"title": "T", "body": ""})
    assert refused.json()["code"] == "github.not_logged_in"


def test_without_a_github_service_or_project_the_api_says_why(api):
    ctx, pid, task_id = api
    ctx.github = None
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        assert client.get("/api/github/status", headers=HEADERS).json()["code"] == "github.not_ready"
        assert client.post(f"/api/projects/{pid}/issues", headers=HEADERS, json={"title": "T", "body": ""}).json()["code"] == "github.not_ready"  # fmt: skip
        missing = client.post("/api/projects/none/issues", headers=HEADERS, json={"title": "T", "body": ""})
    assert missing.status_code == 404
    assert missing.json()["code"] == "project.missing"


def test_a_feature_becomes_a_draft_from_its_title_and_description(tmp_path: Path, home: Path):
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["messages"][1]["content"])
        return reply(form("Cart page", "Show the cart."))

    chats = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        policy=lambda: Policy(home=home, private=(home / ".local" / "share" / "meitapo",)),
        changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
    )  # fmt: skip
    project = chats.new_project(str(home / "shop"), "Shop")
    feature = chats.new_feature(project.id, "Cart", "Show the items in the cart.")
    project_id, draft = asyncio.run(chats.draft_feature_issue(feature.id))
    assert project_id == project.id
    assert draft == issue_draft.Draft("Cart page", "Show the cart.")
    assert sent == ["Request:\nCart\n\nShow the items in the cart."]


def test_a_feature_that_is_not_there_is_refused(tmp_path: Path, home: Path):
    with pytest.raises(ProjectError) as refused:
        asyncio.run(service(tmp_path, home).draft_feature_issue("nope"))
    assert refused.value.code == "feature.missing"


def test_a_feature_draft_goes_through_the_api_and_a_missing_one_is_404(api):
    ctx, pid, _ = api
    feature_id = ctx.chats.projects.get(pid).features[0].id
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        draft = client.post(f"/api/features/{feature_id}/issue/draft", headers=HEADERS)
        assert draft.status_code == 200
        assert draft.json() == {"title": "Cart page", "body": "Show the cart.", "repo": "owner/repo", "repo_code": "", "scope": f"/projects/{pid}"}
        missing = client.post("/api/features/none/issue/draft", headers=HEADERS)
    assert missing.status_code == 404
    assert missing.json()["code"] == "feature.missing"


def test_a_finding_becomes_a_request_with_its_place_its_words_and_its_code():
    request = issue_draft.finding_request(
        "shop/cart.py", "bug", 42, "Total ignores discounts", "The sum skips the discount.", "total = sum(prices)", "total = sum(p.net for p in items)"
    )  # fmt: skip
    assert request.startswith("Code review finding (bug) in shop/cart.py:42: Total ignores discounts")
    assert "The sum skips the discount." in request
    assert "Code:\ntotal = sum(prices)" in request and "Suggested change:\ntotal = sum(p.net for p in items)" in request


def review_of(folder: Path) -> Review:
    finding = Finding(severity="bug", line=42, title="Total ignores discounts", explanation="The sum skips the discount.")
    file = FileReview(path="shop/cart.py", status="modified", additions=1, deletions=1, patch="", findings=[finding])
    return Review(repo="~/shop", repo_path=str(folder), target=Target(), status="done", files=[file])


def review_service(tmp_path: Path, home: Path, *, answer: str = "") -> ReviewService:
    return ReviewService(
        EventBus(), lambda: "http://model", policy=lambda: Policy(home=home), changes=ChangeLog(tmp_path / "changes"),
        root=tmp_path / "reviews", language="Ukrainian",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda request: reply(answer))),
    )  # fmt: skip


def test_a_finding_is_drafted_into_an_issue_and_nothing_is_created(tmp_path: Path, home: Path):
    reviews = review_service(tmp_path, home, answer=form("Fix the cart total", "Apply the discount."))
    review = review_of(home / "shop")
    reviews._reviews[review.id] = review
    finding_id = review.files[0].findings[0].id
    draft = asyncio.run(reviews.draft_issue(review.id, finding_id, home=str(home)))
    assert draft == issue_draft.Draft("Fix the cart total", "Apply the discount.")


def test_a_finding_that_is_not_in_the_review_is_refused(tmp_path: Path, home: Path):
    reviews = review_service(tmp_path, home)
    review = review_of(home / "shop")
    reviews._reviews[review.id] = review
    with pytest.raises(Refusal) as refused:
        asyncio.run(reviews.draft_issue(review.id, "nope"))
    assert refused.value.code == "review.finding_missing"


def test_a_review_finding_goes_through_the_api_one_issue_per_finding(tmp_path: Path, home: Path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else None)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    review = review_of(home / "shop")
    reviews = review_service(tmp_path, home, answer=form("Fix the cart total", "Apply the discount."))
    reviews._reviews[review.id] = review
    finding_id = review.files[0].findings[0].id
    bus = EventBus()
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><html><head><title>Meitapo</title></head></html>")
    ctx = AppContext(
        bus=bus, runtime=ModelRuntime(bus), chats=service(tmp_path, home), token="secret", port=PORT, static_dir=static,
        settings_path=tmp_path / "settings.json", reviews=reviews,
        github=GithubService(runner=fake_gh(), root=tmp_path / "tools", platform=("linux", "amd64")),
    )  # fmt: skip
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        draft = client.post(f"/api/reviews/{review.id}/findings/{finding_id}/issue/draft", headers=HEADERS)
        assert draft.status_code == 200
        assert draft.json() == {"title": "Fix the cart total", "body": "Apply the discount.", "repo": "owner/repo", "repo_code": "", "scope": f"/reviews/{review.id}"}
        made = client.post(f"/api/reviews/{review.id}/issues", headers=HEADERS, json={"title": "Fix the cart total", "body": "Apply the discount."})
        assert made.json() == {"url": URL, "installed": None}
        missing = client.post(f"/api/reviews/{review.id}/findings/nope/issue/draft", headers=HEADERS)
        gone = client.post("/api/reviews/none/issues", headers=HEADERS, json={"title": "T", "body": ""})
    assert (missing.status_code, missing.json()["code"]) == (404, "review.finding_missing")
    assert (gone.status_code, gone.json()["code"]) == (404, "review.missing")


def test_a_draft_refused_by_the_model_being_off_reaches_the_window_with_its_code(api):
    ctx, _, task_id = api
    ctx.chats._base_url = lambda: None  # the model is not running
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.post(f"/api/tasks/{task_id}/issue/draft", headers=HEADERS)
        unknown = client.post("/api/tasks/none/issue/draft", headers=HEADERS)
    assert (refused.status_code, refused.json()["code"]) == (409, "model.not_ready")
    assert (unknown.status_code, unknown.json()["code"]) == (404, "task.missing")
