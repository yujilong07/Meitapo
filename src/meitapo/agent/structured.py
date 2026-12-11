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
"""

from __future__ import annotations

from collections.abc import Callable

import httpx

MAX_ROOM = 8192  # tokens of reasoning allowed before an answer, at most
_room: dict[str, int] = {}  # model server URL -> room its model needed so far


class StructuredError(RuntimeError):
    pass


async def ask_json(
    client: httpx.AsyncClient,
    base_url: str,
    messages: list[dict],
    max_tokens: int,
    schema: dict | None = None,
    temperature: float = 0.2,
    usable: Callable[[str], bool] | None = None,
) -> str:
    """The model's answer text (JSON when `schema` is given). Raises StructuredError when
    the server fails or the answer is still cut off with the most room allowed.
    `usable`: says whether an answer cut off at the limit already holds what was asked."""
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
            response = await client.post(f"{base_url}/v1/chat/completions", json=payload)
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
        if not reasoned or room >= MAX_ROOM:
            raise StructuredError(f"the answer was cut off at the length limit ({max_tokens + room} tokens)")
        used = int((data.get("usage") or {}).get("completion_tokens") or max_tokens + room)
        _room[base_url] = min(MAX_ROOM, max(2 * used, room + max_tokens))
    raise StructuredError(f"the answer was cut off at the length limit ({max_tokens + _room.get(base_url, 0)} tokens)")


def forget(base_url: str | None = None) -> None:
    """Forget what was learned (a server restarted with another model; tests)."""
    if base_url is None:
        _room.clear()
    else:
        _room.pop(base_url, None)
