"""A big request split into features: the form the model gives, the features made from it,
and the refusals that keep a bad split from making anything."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from meitapo.agent import split, structured
from meitapo.agent.changes import ChangeLog
from meitapo.agent.workspace import Policy
from meitapo.app.chat import ChatService
from meitapo.app.events import EventBus
from meitapo.app.projects import ProjectError


def form(*features: dict) -> str:
    return json.dumps({"features": list(features)}, ensure_ascii=False)


def reply(content: str) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]})


def service(home: Path, tmp_path: Path, base_url: str | None = "http://model", answer: str = "") -> ChatService:
    policy = Policy(home=home, private=(home / ".local" / "share" / "meitapo",))
    return ChatService(
        EventBus(), lambda: base_url, root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda request: reply(answer))),
        policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
    )  # fmt: skip


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "shop").mkdir(parents=True)
    (home / ".local" / "share" / "meitapo").mkdir(parents=True)
    return home


def test_the_form_becomes_features_with_their_words_kept_and_blanks_dropped():
    drafts = split.parse(form({"title": "  Кошик  ", "details": "Додати\nтовари"}, {"title": "", "details": "x"}, {"title": "Оплата", "details": ""}))
    assert drafts == [split.Draft("Кошик", "Додати товари"), split.Draft("Оплата", "")]  # fmt: skip


def test_no_more_than_eight_features_are_taken_from_a_form():
    drafts = split.parse(form(*({"title": f"F{n}", "details": ""} for n in range(12))))
    assert [d.title for d in drafts] == [f"F{n}" for n in range(8)]


@pytest.mark.parametrize("text", ["не JSON", "{}", '{"features": []}', form({"title": "", "details": "x"})])
def test_no_usable_form_is_no_split(text: str):
    with pytest.raises(structured.StructuredError):
        split.parse(text)


def test_derive_asks_the_model_for_a_form_of_features(home: Path):
    seen: list[dict] = []

    def model(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return reply(form({"title": "Кошик", "details": "Додати товари"}))

    async def run() -> list[split.Draft]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(model)) as client:
            return await split.derive(client, "http://model", "Зроби магазин: кошик")

    assert asyncio.run(run()) == [split.Draft("Кошик", "Додати товари")]
    assert seen[0]["response_format"]["type"] == "json_schema"  # the form is asked for, not hoped for
    assert "Зроби магазин: кошик" in seen[0]["messages"][1]["content"]


def test_a_split_makes_features_in_the_project_each_with_its_own_chat_and_none_started(home: Path, tmp_path: Path):
    chats = service(home, tmp_path, answer=form({"title": "Кошик", "details": "Додати товари"}, {"title": "Оплата", "details": ""}))
    project = chats.new_project(str(home / "shop"))
    made = asyncio.run(chats.split_project(project.id, "Зроби магазин: кошик і оплата"))
    assert [(f.title, f.details, f.done) for f in made] == [("Кошик", "Додати товари", False), ("Оплата", "", False)]
    assert len({f.chat_id for f in made}) == 2  # each feature: a chat of its own, a fresh context
    assert [f.id for f in chats.projects.get(project.id).features] == [f.id for f in made]


@pytest.mark.parametrize(
    "request_, base_url, message",
    [
        ("  ", "http://model", "empty"),
        ("x" * (split.REQUEST_LENGTH + 1), "http://model", "longer than"),
        ("Зроби щось", None, "not running"),
    ],
)
def test_a_split_refuses_a_request_it_cannot_split_and_makes_nothing(home: Path, tmp_path: Path, request_: str, base_url, message: str):
    chats = service(home, tmp_path, base_url=base_url)
    project = chats.new_project(str(home / "shop"))
    with pytest.raises(ProjectError, match=message):
        asyncio.run(chats.split_project(project.id, request_))
    assert chats.projects.get(project.id).features == []


def test_a_split_the_model_cannot_make_is_refused_and_makes_nothing(home: Path, tmp_path: Path):
    chats = service(home, tmp_path, answer="не JSON")
    project = chats.new_project(str(home / "shop"))
    with pytest.raises(ProjectError, match="could not be split"):
        asyncio.run(chats.split_project(project.id, "Зроби щось"))
    assert chats.projects.get(project.id).features == []


def test_a_split_over_the_api_is_refused_while_no_model_runs_and_makes_nothing(tmp_path: Path):
    from fastapi.testclient import TestClient
    from test_app import ORIGIN, _app

    from meitapo.app.server import TOKEN_HEADER

    app, ctx = _app(tmp_path)  # the app has no model running
    headers = {TOKEN_HEADER: "secret"}
    (tmp_path / "shop").mkdir()
    with TestClient(app, base_url=ORIGIN) as client:
        project = client.post("/api/projects", headers=headers, json={"folder": str(tmp_path / "shop")}).json()
        refused = client.post(f"/api/projects/{project['id']}/split", headers=headers, json={"request": "Зроби магазин"})
        assert refused.status_code == 409 and "not running" in refused.text
        assert ctx.chats.projects.get(project["id"]).features == []
