"""A GitHub issue (or a pull request) drafted from a task's request: a title and a Markdown body,
written by the model from the request only (a pull request: and the diff). The user sees the draft and edits it; nothing is created until
the user approves it (app/github.py). Like agent/split.py, the model answers a form the app
reads itself, and a home folder in the text is written as `~`, so the issue does not carry
the user's home path to GitHub.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

import httpx

from meitapo.agent import structured
from meitapo.github.cli import BODY_LENGTH, TITLE_LENGTH

ANSWER_TOKENS = 1500
CODE_LENGTH = 4000  # characters of code a finding carries into the request

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "body": {"type": "string"}},
    "required": ["title", "body"],
}

SYSTEM = (
    "You write a GitHub issue for a software project from a request for work: a short title, and a "
    "body in Markdown that says what the work must do and how to tell it is done. Use the request's "
    "facts only; do not add steps, names or details the request does not give. Write in English."
)


PULL_SYSTEM = (
    "You write a GitHub pull request for a software project: a short title in the imperative, and a "
    "body in Markdown that says what the change does and why, in a few sentences or bullets. Use the "
    "request and the diff only: do not claim tests passed, and do not mention anything the diff does "
    "not show. Write in English."
)


@dataclass(frozen=True)
class Draft:
    title: str
    body: str


def parse(text: str, home: str = "") -> Draft:
    """The model's form as an issue. Raises structured.StructuredError when it holds no title."""
    try:
        data = json.loads(text)
    except ValueError:
        raise structured.StructuredError("the draft was not valid JSON") from None
    if not isinstance(data, dict):
        raise structured.StructuredError("the draft was not a form with a title and a body")
    title = scrub(" ".join(str(data.get("title") or "").split()), home)[:TITLE_LENGTH]
    body = scrub(str(data.get("body") or "").strip(), home)[:BODY_LENGTH]
    if not title:
        raise structured.StructuredError("the draft has no title")
    return Draft(title, body)


def scrub(text: str, home: str) -> str:
    """The text with the user's home folder written as `~`. Nothing when `home` is empty or the root."""
    if len(home) <= 1:
        return text
    # Not when more of a name follows (`/home/me` in `/home/meilong`, `/home/me-x`, `/home/me.d`); a
    # full stop or a hyphen that ends a sentence still ends the path.
    return re.sub(re.escape(home) + r"(?![\w]|[.-]\w)", "~", text)


def finding_request(
    file: str, severity: str, line: int | None, title: str, explanation: str, old_code: str, new_code: str
) -> str:
    """A code review finding as the request an issue is drafted from: where it is, what it says, the code."""
    where = f"{file}:{line}" if line else file
    parts = [f"Code review finding ({severity}) in {where}: {title}"]
    if explanation:
        parts.append(explanation)
    if old_code:
        parts.append(f"Code:\n{old_code[:CODE_LENGTH]}")
    if new_code:
        parts.append(f"Suggested change:\n{new_code[:CODE_LENGTH]}")
    return "\n\n".join(parts)


def pull_request(request: str, files: list[str], diff: str) -> str:
    """The request a pull request is drafted from: the work asked for, the files the user chose, the diff."""
    parts = [f"Work asked for:\n{request}"] if request.strip() else []
    if files:
        parts.append("Files in the pull request:\n" + "\n".join(f"- {name}" for name in files))
    if diff.strip():
        parts.append(f"Diff:\n{diff}")
    return "\n\n".join(parts)


async def derive(
    client: httpx.AsyncClient, base_url: str, request: str, home: str = "", system: str = SYSTEM
) -> Draft:
    """One short request to the model. Raises structured.StructuredError when no usable form came back."""
    text = await structured.ask_json(
        client, base_url,
        [{"role": "system", "content": system}, {"role": "user", "content": f"Request:\n{request}"}],
        ANSWER_TOKENS, SCHEMA, temperature=0.1,
    )  # fmt: skip
    return parse(text, home)


async def derive_pull(client: httpx.AsyncClient, base_url: str, request: str, home: str = "") -> Draft:
    """The same, for a pull request (`pull_request` builds the request)."""
    return await derive(client, base_url, request, home, system=PULL_SYSTEM)
