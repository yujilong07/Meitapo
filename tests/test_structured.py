"""A structured request survives a model that reasons before every answer (gpt-oss)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from scripted import cut

from meitapo.agent import structured


def ask(replies: list[dict], max_tokens: int = 700, url: str = "http://model") -> tuple[str, list[dict]]:
    sent: list[dict] = []

    def server(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json=replies.pop(0))

    async def go() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
            return await structured.ask_json(client, url, [{"role": "user", "content": "plan"}], max_tokens)

    return asyncio.run(go()), sent


def done(content: str) -> dict:
    return {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}


def test_an_answer_cut_while_reasoning_is_asked_again_with_room_and_the_room_is_kept():
    text, sent = ask([cut(reasoning="We need to plan files...", used=700), done('{"files": []}')])
    assert text == '{"files": []}'
    assert [r["max_tokens"] for r in sent] == [700, 2100]  # room for the reasoning it showed (2x700)
    _, later = ask([done("{}")], max_tokens=200)
    assert later[0]["max_tokens"] == 200 + 1400  # the next request has the room from the start
    _, other = ask([done("{}")], max_tokens=200, url="http://other")
    assert other[0]["max_tokens"] == 200  # learned per model server


def test_an_answer_cut_without_reasoning_is_an_error_and_not_retried():
    with pytest.raises(structured.StructuredError, match="cut off at the length limit \\(700 tokens\\)"):
        ask([cut(content='{"files": [')])


def test_the_room_has_a_limit():
    with pytest.raises(structured.StructuredError, match="cut off"):
        ask([cut(reasoning="...", used=20000), cut(reasoning="...", used=20000)])
    _, sent = ask([done("{}")])
    assert sent[0]["max_tokens"] == 700 + structured.MAX_ROOM


def test_a_server_error_is_an_error():
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="model crashed")

    async def go() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(broken)) as client:
            return await structured.ask_json(client, "http://model", [], 100)

    with pytest.raises(structured.StructuredError, match="HTTP 500"):
        asyncio.run(go())
