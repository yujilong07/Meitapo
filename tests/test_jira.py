"""Jira issues (meitapo/jira/api.py, app/jira.py, decision 95): what a request holds, what Jira's answers
become, what the settings keep, and the routes. Nothing reaches the network: httpx.MockTransport answers."""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from meitapo.agent.changes import ChangeLog
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.jira import JiraService, account_of
from meitapo.app.runtime import ModelRuntime
from meitapo.app.routes.settings import JiraPatch, _check_jira_patch
from meitapo.app.server import TOKEN_HEADER, AppContext, create_app
from meitapo.errors import Refusal
from meitapo.jira import api
from meitapo.settings import JiraSettings, Settings, load_settings

SITE = "https://team.atlassian.net"
TOKEN = "ATATT-secret-token"
PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"
HEADERS = {TOKEN_HEADER: "server-secret"}
TASK_TYPES = {
    "issueTypes": [
        {"id": "10001", "name": "Bug", "subtask": False},
        {"id": "10002", "name": "Sub-task", "subtask": True},
        {"id": "10003", "name": "Task", "subtask": False},
    ]
}


def account(**changes) -> api.Account:
    return replace(api.Account(site=SITE, email="dev@example.org", token=TOKEN, project="SHOP"), **changes)


def answer(status: int, body: object | None = None) -> httpx.Response:
    return httpx.Response(status, json=body if body is not None else {})


def client_with(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


# -- the rules of a request (no network) -----------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "site"),
    [(SITE, SITE), (SITE + "/", SITE), ("  https://TEAM.atlassian.net  ", SITE)],
)
def test_a_site_is_a_bare_https_atlassian_address(raw: str, site: str):
    assert api.check_site(raw) == site


@pytest.mark.parametrize(
    "site",
    [
        "http://team.atlassian.net",  # not https: the token would travel in the clear
        "https://team.atlassian.net/browse/SHOP",
        "https://evil.example",
        "https://atlassian.net",
        "https://a.b.atlassian.net",
        "https://user@team.atlassian.net",
        "https://team.atlassian.net:443",
        "https://localhost",
        "team.atlassian.net",
        "https://team.atlassian.net.evil.example",
        "https://my team.atlassian.net",  # a space is no part of a host name (httpx would not build the URL)
        "https://te%61m.atlassian.net",
        "https://team_x.atlassian.net",
        "https://.atlassian.net",
    ],
)
def test_a_token_never_goes_to_any_other_site(site: str):
    with pytest.raises(Refusal) as refused:
        api.check_site(site)
    assert refused.value.code == "jira.bad_site"


@pytest.mark.parametrize(("raw", "key"), [("shop", "SHOP"), (" WEB2 ", "WEB2"), ("my_app", "MY_APP")])
def test_a_project_key_is_written_as_jira_writes_it(raw: str, key: str):
    assert api.check_project(raw) == key


@pytest.mark.parametrize("raw", ["", "1SHOP", "S", "SHOP-1", "shop app"])
def test_a_project_key_jira_cannot_have_is_refused(raw: str):
    with pytest.raises(Refusal) as refused:
        api.check_project(raw)
    assert refused.value.code == "jira.bad_project"


def test_a_title_is_one_line_and_held_to_jiras_limit():
    assert api.check_title("  Cart\n page  ") == "Cart page"
    with pytest.raises(Refusal) as empty:
        api.check_title(" \n ")
    assert empty.value.code == "jira.title_empty"
    with pytest.raises(Refusal) as long:
        api.check_title("x" * (api.TITLE_LENGTH + 1))
    assert long.value.code == "jira.title_long"


def test_a_body_past_the_limit_is_refused():
    with pytest.raises(Refusal) as refused:
        api.check_body("x" * (api.BODY_LENGTH + 1))
    assert refused.value.code == "jira.body_long"


def test_plain_text_becomes_jiras_document_with_paragraphs_and_breaks():
    doc = api.document("First line\nsecond\n\nThird\x00\x07 block")
    assert doc == {
        "version": 1,
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "First line"},
                    {"type": "hardBreak"},
                    {"type": "text", "text": "second"},
                ],
            },
            {"type": "paragraph", "content": [{"type": "text", "text": "Third block"}]},
        ],
    }
    assert api.document("")["content"] == [{"type": "paragraph"}]


def test_the_issue_type_is_task_when_the_project_has_it_and_never_a_subtask():
    assert api.task_type(TASK_TYPES) == "10003"
    assert api.task_type({"issueTypes": [{"id": "1", "name": "Story", "subtask": False}]}) == "1"
    with pytest.raises(Refusal) as refused:
        api.task_type({"issueTypes": [{"id": "2", "name": "Sub-task", "subtask": True}]})
    assert refused.value.code == "jira.no_issue_type"


# -- the requests (a mock transport answers) ---------------------------------------------------


def test_an_issue_is_created_with_the_token_in_basic_auth_and_its_address_back():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            return answer(200, TASK_TYPES)
        return answer(201, {"id": "10042", "key": "SHOP-42", "self": SITE + "/rest/api/3/issue/10042"})

    created = api.create(client_with(handler), account(), "Cart page", "Show the cart.\n\nSecond paragraph.")
    assert created == api.Created(key="SHOP-42", url=f"{SITE}/browse/SHOP-42")

    get, post = seen
    assert get.url == f"{SITE}/rest/api/3/project/SHOP"
    assert post.url == f"{SITE}/rest/api/3/issue"
    expected = "Basic " + base64.b64encode(f"dev@example.org:{TOKEN}".encode()).decode()
    assert post.headers["Authorization"] == expected and get.headers["Authorization"] == expected
    sent = json.loads(post.content)
    assert sent["fields"]["project"] == {"key": "SHOP"}
    assert sent["fields"]["issuetype"] == {"id": "10003"}
    assert sent["fields"]["summary"] == "Cart page"
    assert sent["fields"]["description"]["content"][0]["content"] == [{"type": "text", "text": "Show the cart."}]


def test_nothing_is_sent_when_the_title_or_the_site_is_wrong():
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no request may leave for a refused issue")

    with pytest.raises(Refusal) as empty:
        api.create(client_with(handler), account(), "  ", "")
    assert empty.value.code == "jira.title_empty"
    with pytest.raises(Refusal) as site:
        api.create(client_with(handler), account(site="https://evil.example"), "T", "")
    assert site.value.code == "jira.bad_site"


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "jira.unauthorized"), (403, "jira.unauthorized"), (500, "jira.failed"), (503, "jira.failed")],
)
def test_a_refused_login_or_a_failing_jira_is_its_code_and_nothing_is_posted(status: int, code: str):
    posted: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            posted.append("POST")
        return answer(status)

    with pytest.raises(Refusal) as refused:
        api.create(client_with(handler), account(), "T", "")
    assert refused.value.code == code and posted == []


def test_a_project_jira_does_not_have_is_a_404_with_the_key():
    with pytest.raises(Refusal) as refused:
        api.create(client_with(lambda request: answer(404)), account(), "T", "")
    assert refused.value.code == "jira.no_project" and refused.value.params == {"project": "SHOP"}


def test_jiras_own_words_for_a_rejected_issue_are_its_detail():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return answer(200, TASK_TYPES)
        return answer(400, {"errorMessages": [], "errors": {"summary": "Summary is required."}})

    with pytest.raises(Refusal) as refused:
        api.create(client_with(handler), account(), "T", "")
    assert refused.value.code == "jira.rejected" and refused.value.params == {"detail": "Summary is required."}


@pytest.mark.parametrize("body", [{"errors": ["Summary is required."]}, {"errorMessages": "nope", "errors": "x"}, ["x"]])
def test_a_rejection_in_an_unexpected_shape_is_a_refusal_not_a_crash(body):
    def handler(request: httpx.Request) -> httpx.Response:
        return answer(200, TASK_TYPES) if request.method == "GET" else answer(400, body)

    with pytest.raises(Refusal) as refused:
        api.create(client_with(handler), account(), "T", "")
    assert refused.value.code == "jira.rejected" and refused.value.params == {"detail": ""}


def test_a_url_httpx_cannot_build_is_unreachable_not_a_crash():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.InvalidURL("bad")

    with pytest.raises(Refusal) as refused:
        api.create(client_with(handler), account(), "T", "")
    assert refused.value.code == "jira.unreachable"


def test_a_network_failure_is_unreachable_and_the_token_is_in_no_message():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(Refusal) as refused:
        api.create(client_with(handler), account(), "T", "")
    assert refused.value.code == "jira.unreachable"
    assert TOKEN not in str(refused.value) and TOKEN not in repr(refused.value.params)


# -- the service and the settings -------------------------------------------------------------


def test_the_settings_say_whether_a_token_is_set_and_never_show_it():
    settings = Settings(jira=JiraSettings(site=SITE, email="dev@example.org", token=TOKEN, project="SHOP"))
    view = settings.view()
    assert view["jira"] == {"site": SITE, "email": "dev@example.org", "project": "SHOP", "token_set": True}
    assert TOKEN not in json.dumps(view)


def test_jira_is_configured_only_with_a_site_an_email_and_a_token():
    assert account_of(JiraSettings(site=SITE, email="a@b.c")) is None
    assert account_of(JiraSettings(site=SITE, email="a@b.c", token=TOKEN)) == api.Account(
        site=SITE, email="a@b.c", token=TOKEN, project=""
    )


def test_the_service_uses_the_project_it_is_given_or_the_settings_one():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            seen.append(request.url.path)
            return answer(200, TASK_TYPES)
        return answer(201, {"key": "WEB-7"})

    service = JiraService(account=lambda: account(project="SHOP"), client_factory=lambda: client_with(handler))
    made = service.create_issue("T", "", "web")
    assert made.key == "WEB-7" and made.url == f"{SITE}/browse/WEB-7"
    assert seen == ["/rest/api/3/project/WEB"]
    service.create_issue("T", "", "")
    assert seen[-1] == "/rest/api/3/project/SHOP"


def test_the_service_without_settings_refuses_before_any_request():
    service = JiraService(account=lambda: None, client_factory=lambda: client_with(lambda r: answer(500)))
    with pytest.raises(Refusal) as refused:
        service.create_issue("T", "", "SHOP")
    assert refused.value.code == "jira.not_configured"
    assert service.status().configured is False


# -- the routes -------------------------------------------------------------------------------


@pytest.fixture
def routes(tmp_path: Path):
    bus = EventBus()
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><html><head><title>Meitapo</title></head></html>")
    settings_path = tmp_path / "settings.json"
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.method == "GET":
            return answer(200, TASK_TYPES)
        return answer(201, {"key": "SHOP-5"})

    jira = JiraService(
        account=lambda: account_of(load_settings(settings_path).jira),
        client_factory=lambda: client_with(handler),
    )
    chats = ChatService(bus, lambda: None, root=tmp_path / "chats", changes=ChangeLog(tmp_path / "changes"))
    ctx = AppContext(
        bus=bus, runtime=ModelRuntime(bus), chats=chats, token="server-secret", port=PORT, static_dir=static,
        settings_path=settings_path, jira=jira,
    )  # fmt: skip
    return ctx, seen


def test_the_settings_are_saved_through_the_api_and_the_token_is_never_sent_back(routes):
    ctx, _ = routes
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        assert client.get("/api/jira/status", headers=HEADERS).json() == {"configured": False, "site": "", "project": ""}
        saved = client.patch(
            "/api/settings", headers=HEADERS,
            json={"jira": {"site": SITE + "/", "email": " dev@example.org ", "token": TOKEN, "project": "shop"}},
        )  # fmt: skip
        assert saved.status_code == 200
        assert saved.json()["jira"] == {"site": SITE + "/", "email": "dev@example.org", "project": "SHOP", "token_set": True}
        assert TOKEN not in saved.text
        assert client.get("/api/state", headers=HEADERS).json()["settings"]["jira"]["token_set"] is True
        assert client.get("/api/jira/status", headers=HEADERS).json() == {"configured": True, "site": SITE + "/", "project": "SHOP"}  # fmt: skip


def test_a_patch_leaves_out_fields_it_does_not_name_and_an_empty_one_removes_its_field(routes):
    ctx, _ = routes
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        client.patch("/api/settings", headers=HEADERS, json={"jira": {"site": SITE, "email": "a@b.c", "token": TOKEN}})
        client.patch("/api/settings", headers=HEADERS, json={"jira": {"project": "SHOP"}})
        kept = load_settings(ctx.settings_path).jira
        assert (kept.site, kept.email, kept.token, kept.project) == (SITE, "a@b.c", TOKEN, "SHOP")
        client.patch("/api/settings", headers=HEADERS, json={"jira": {"project": ""}})
        assert load_settings(ctx.settings_path).jira.project == ""


@pytest.mark.parametrize(
    ("patch", "code"),
    [({"site": "https://evil.example"}, "jira.bad_site"), ({"project": "x y"}, "jira.bad_project")],
)
def test_a_site_or_project_that_cannot_work_is_refused_when_saved(routes, patch: dict, code: str):
    ctx, _ = routes
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.patch("/api/settings", headers=HEADERS, json={"jira": patch})
        assert refused.status_code == 422 and refused.json()["code"] == code
    assert load_settings(ctx.settings_path).jira == JiraSettings()


def test_an_approved_issue_is_created_and_its_address_comes_back(routes):
    ctx, seen = routes
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        client.patch("/api/settings", headers=HEADERS, json={"jira": {"site": SITE, "email": "a@b.c", "token": TOKEN, "project": "SHOP"}})
        made = client.post("/api/jira/issues", headers=HEADERS, json={"title": "Cart page", "body": "Show the cart.", "project": ""})  # fmt: skip
        assert made.status_code == 200
        assert made.json() == {"key": "SHOP-5", "url": f"{SITE}/browse/SHOP-5"}
        assert [r.method for r in seen] == ["GET", "POST"]


def test_without_settings_the_issue_is_refused_with_its_code_and_nothing_is_sent(routes):
    ctx, seen = routes
    with TestClient(create_app(ctx), base_url=ORIGIN) as client:
        refused = client.post("/api/jira/issues", headers=HEADERS, json={"title": "T", "body": "", "project": "SHOP"})
        assert refused.status_code == 409 and refused.json()["code"] == "jira.not_configured"
    assert seen == []


def test_a_patch_with_a_bad_site_is_an_unprocessable_answer_with_the_code():
    with pytest.raises(HTTPException) as raised:
        _check_jira_patch(JiraPatch(site="http://team.atlassian.net"))
    assert raised.value.status_code == 422
    assert isinstance(raised.value.__cause__, Refusal) and raised.value.__cause__.code == "jira.bad_site"
