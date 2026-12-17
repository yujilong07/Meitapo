"""One structured request to the model: a short JSON answer the app reads itself (a
build plan, how to check a project, a diagnosis, a review verdict).

`max_tokens` is the budget for the answer. Reasoning models (gpt-oss) reason before
every answer even when the template is asked not to, and the reasoning counts against
the same limit: a plan sized for 700 tokens was cut off mid-reasoning, the app read no
plan, the build "failed" and the model then described a build that never happened; a
check plan sized for 200 tokens was cut the same way, and the project was never run.

So the budget is sized from the model, not from a constant: when a reply is cut while
the model reasoned, it is asked again (the prompt is cached) with room for the reasoning
it showed, and that room is kept for later requests to the same server. Templates that
read a reasoning effort are asked to reason little; others ignore the hint.

A whole file is not short: Gemma 4 12B's service for deskflow-mini ran past 3,000 tokens
in one run of three, and the build stopped there. Asked to `go_on`, an answer cut at the
limit is continued where it stopped (the server prefills the assistant's message), so the
model's context is the limit, not a number: it ends when the server says the context is
full, or when the text goes round in a loop (agent/loops.py).
"""

from __future__ import annotations

import re
from collections.abc import Callable

import httpx

from meitapo import tomodel
from meitapo.agent.loops import repeating

MAX_ROOM = 8192  # tokens of reasoning allowed before an answer, at most
_room: dict[str, int] = {}  # model server URL -> room its model needed so far


class StructuredError(RuntimeError):
    pass


_THINK_TAG = re.compile(r"<think>.*?</think>|</?think>", re.DOTALL)


def without_thoughts(text: str) -> str:
    """An answer without the thinking models leak into it (`<think>` tags, even with thinking off)."""
    return _THINK_TAG.sub("", text)


def too_long(status: int, body: str) -> bool:
    """The model's server refused the prompt as longer than its context (llama.cpp's
    `exceed_context_size_error`)."""
    return status == 400 and ("exceed_context_size" in body or "exceeds the available context size" in body)


async def ask_json(
    client: httpx.AsyncClient,
    base_url: str,
    messages: list[dict],
    max_tokens: int,
    schema: dict | None = None,
    temperature: float = 0.2,
    usable: Callable[[str], bool] | None = None,
    go_on: bool = False,
) -> str:
    """The model's answer text (JSON when `schema` is given). Raises StructuredError when
    the server fails or the answer is still cut off with the most room allowed.
    `usable`: says whether an answer cut off at the limit already holds what was asked.
    `go_on`: an answer cut off at the limit is continued until it ends (`_go_on`)."""
    for _ in range(2):
        room = _room.get(base_url, 0)
        payload: dict = {
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens + room,
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "low"},
        }
        if schema:
            payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
        try:
            response = await client.post(f"{base_url}/v1/chat/completions", json=tomodel.current().outgoing(payload, "question"))
            if response.status_code != 200:
                raise StructuredError(f"model server answered HTTP {response.status_code}: {response.text[:200]}")
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise StructuredError(f"no usable answer from the model: {exc}") from exc
        content = message.get("content") or ""
        reasoned = bool((message.get("reasoning_content") or "").strip())
        if choice.get("finish_reason") != "length" or (usable is not None and usable(content)):
            return content
        if go_on and content.strip():
            return await _go_on(client, base_url, payload, content)
        if not reasoned or room >= MAX_ROOM:
            raise StructuredError(f"the answer was cut off at the length limit ({max_tokens + room} tokens)")
        used = int((data.get("usage") or {}).get("completion_tokens") or max_tokens + room)
        _room[base_url] = min(MAX_ROOM, max(2 * used, room + max_tokens))
    raise StructuredError(f"the answer was cut off at the length limit ({max_tokens + _room.get(base_url, 0)} tokens)")


async def _go_on(client: httpx.AsyncClient, base_url: str, payload: dict, content: str) -> str:
    """Continue an answer cut at the length limit where it stopped, as often as it is cut:
    the server continues the assistant's last message, and its prompt is cached."""
    while True:
        if (looped := repeating(content, whole=True)) is not None:
            raise StructuredError(f"the answer went round in a loop after {looped} characters")
        more = dict(payload, messages=[*payload["messages"], {"role": "assistant", "content": content}])
        try:
            response = await client.post(f"{base_url}/v1/chat/completions", json=tomodel.current().outgoing(more, "question"))
            if response.status_code == 400 and "exceed" in response.text:
                raise StructuredError(
                    f"the answer did not fit in the model's context: it was cut after {len(content)} characters"
                )
            if response.status_code != 200:
                raise StructuredError(f"model server answered HTTP {response.status_code}: {response.text[:200]}")
            choice = response.json()["choices"][0]
            reply = choice["message"].get("content") or ""
        except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
            raise StructuredError(f"no usable answer from the model: {exc}") from exc
        # llama-server b13024 sends the whole message (what was prefilled, then the new
        # text); a server that sends only the new text is continued the same way.
        piece = reply[len(content) :] if reply.startswith(content) else reply
        content += piece
        if choice.get("finish_reason") != "length":
            return content
        if not piece:
            raise StructuredError(f"the answer was cut after {len(content)} characters and did not go on")


def forget(base_url: str | None = None) -> None:
    """Forget what was learned (a server restarted with another model; tests)."""
    if base_url is None:
        _room.clear()
    else:
        _room.pop(base_url, None)
