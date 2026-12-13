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


def go_on(replies: list[dict | httpx.Response]) -> tuple[str, list[dict]]:
    sent: list[dict] = []

    def server(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        reply = replies.pop(0)
        return reply if isinstance(reply, httpx.Response) else httpx.Response(200, json=reply)

    async def go() -> str:
        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
            return await structured.ask_json(client, "http://model", [{"role": "user", "content": "file"}], 3000, go_on=True)

    return asyncio.run(go()), sent


def test_a_long_answer_goes_on_where_it_was_cut():
    # llama-server sends the whole message back (the prefilled part, then the new text).
    text, sent = go_on([cut(content="```python\nA"), cut(content="```python\nAB"), done("```python\nABC\n```")])
    assert text == "```python\nABC\n```"
    # A server that sends only the new text is continued the same way.
    assert go_on([cut(content="```python\nA"), cut(content="B"), done("C\n```")])[0] == text
    # Each request continues the answer so far (the server prefills it), not a new one.
    assert [r["messages"][-1] for r in sent[1:]] == [
        {"role": "assistant", "content": "```python\nA"},
        {"role": "assistant", "content": "```python\nAB"},
    ]


def test_an_answer_ends_when_the_context_is_full_or_it_goes_round():
    full = httpx.Response(400, json={"error": {"type": "exceed_context_size_error"}})
    with pytest.raises(structured.StructuredError, match="did not fit in the model's context"):
        go_on([cut(content="```python\nA"), full])
    unit = "    assert service.book(desk, start, end) is not None  # the same booking again\n"
    with pytest.raises(structured.StructuredError, match="went round in a loop"):
        go_on([cut(content="```python\n" + unit * 2), cut(content=unit * 8)])
    with pytest.raises(structured.StructuredError, match="did not go on"):
        go_on([cut(content="```python\nA"), cut(content="")])
