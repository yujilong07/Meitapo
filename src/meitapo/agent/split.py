"""Splitting a big request into features (the orchestrator's first step): one short request to
the model, answered as a form of features, each with a title and the details it must cover.

Each feature then gets a chat of its own, so its work starts with a fresh context, as the
user starts it (the app does not start them by itself). The request is the user's own words:
the model may not add a feature the request does not ask for, and a request that is one piece
of work stays one feature.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import httpx

from meitapo.agent import structured

MAX_FEATURES = 8
TITLE_LENGTH = 120
DETAILS_LENGTH = 2000
REQUEST_LENGTH = 12000  # characters: a longer request is refused, not cut
ANSWER_TOKENS = 1200

SCHEMA = {
    "type": "object",
    "properties": {
        "features": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_FEATURES,
            "items": {
                "type": "object",
                "properties": {"title": {"type": "string"}, "details": {"type": "string"}},
                "required": ["title", "details"],
            },
        },
    },
    "required": ["features"],
}

SYSTEM = (
    "You split a request for work on a software project into features: pieces of work that can each "
    "be done and checked on their own, in the order they should be done. For each feature: title, "
    "a short name; details, what it must do, taken from the request only. Do not add a feature the "
    "request does not ask for. A request that is one piece of work is one feature. Write in the "
    "request's language."
)


@dataclass(frozen=True)
class Draft:
    title: str
    details: str


def parse(text: str) -> list[Draft]:
    """The model's form as features. Raises structured.StructuredError when it holds none."""
    try:
        data = json.loads(text)
    except ValueError:
        raise structured.StructuredError("the split was not valid JSON") from None
    items = data.get("features") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise structured.StructuredError("the split was not a form of features")
    drafts: list[Draft] = []
    for item in items[:MAX_FEATURES]:
        if not isinstance(item, dict):
            continue
        title = " ".join(str(item.get("title") or "").split())[:TITLE_LENGTH]
        details = " ".join(str(item.get("details") or "").split())[:DETAILS_LENGTH]
        if title:
            drafts.append(Draft(title, details))
    if not drafts:
        raise structured.StructuredError("the split named no feature")
    return drafts


async def derive(client: httpx.AsyncClient, base_url: str, request: str) -> list[Draft]:
    """One short request to the model. Raises structured.StructuredError when no usable form came back."""
    text = await structured.ask_json(
        client, base_url,
        [{"role": "system", "content": SYSTEM}, {"role": "user", "content": f"Request:\n{request}"}],
        ANSWER_TOKENS, SCHEMA, temperature=0.1,
    )  # fmt: skip
    return parse(text)
