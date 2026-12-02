"""The model as a code reviewer: one file at a time, answers in a fixed JSON shape.

The answer's shape is enforced by llama-server (a JSON schema becomes a
grammar), so even a small model cannot return something the UI cannot show.
Each file gets a fresh context: the reviewer never sees how the code's author
(person or agent) reasoned, so it does not inherit their blind spots.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

import httpx

from meitapo.review.checks import CheckFinding
from meitapo.review.diff import FileDiff

SEVERITIES = ["bug", "security", "performance", "style", "suggestion"]
LANGUAGE_REMINDERS = {"Ukrainian": "Пиши summary, title та explanation українською мовою."}
MAX_FINDINGS = 8

FILE_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "maxItems": MAX_FINDINGS,
            "items": {
                "type": "object",
                "properties": {
                    "severity": {"type": "string", "enum": SEVERITIES},
                    "line": {"type": "integer"},
                    "title": {"type": "string"},
                    "explanation": {"type": "string"},
                    "old_code": {"type": "string"},
                    "new_code": {"type": "string"},
                },
                "required": ["severity", "line", "title", "explanation", "old_code", "new_code"],
            },
        },
    },
    "required": ["summary", "findings"],
}
OVERVIEW_SCHEMA = {"type": "object", "properties": {"overview": {"type": "string"}}, "required": ["overview"]}


def _system(language: str | None) -> str:
    reply = f"Write in {language}." if language else "Write in the language of the code comments, or English."
    return (
        "You are a senior developer reviewing a change for a student who wants to learn. "
        "You get one file's diff: lines with + were added, lines with - were removed, numbers are lines "
        "in the new version.\n"
        "summary: 2-4 sentences on what this change does and whether it looks right.\n"
        "findings: only real problems in the added or changed lines, most important first; an empty "
        "list is a good answer when the code is fine. For each: severity, the line number, a short title, "
        "an explanation of the better practice and WHY it is better, and a fix: old_code copied exactly "
        "from the new version and the new_code to replace it with (both empty if there is no simple fix).\n"
        "Ignore blank lines and pure formatting. Tool findings are exact: do not repeat them as findings, "
        "but use them in the summary. "
        "A fix must keep the code working: never delete what the code needs. "
        f"{reply}"
    )


@dataclass(frozen=True)
class ModelFinding:
    severity: str
    line: int | None
    title: str
    explanation: str
    old_code: str
    new_code: str


@dataclass(frozen=True)
class FileVerdict:
    summary: str
    findings: list[ModelFinding]


class ReviewError(RuntimeError):
    pass


async def _ask(client: httpx.AsyncClient, base_url: str, messages: list[dict], schema: dict, max_tokens: int) -> dict:
    response = await client.post(
        f"{base_url}/v1/chat/completions",
        json={
            "messages": messages,
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": False},
            "response_format": {"type": "json_schema", "json_schema": {"name": "review", "schema": schema}},
        },
    )
    if response.status_code != 200:
        raise ReviewError(f"model server answered HTTP {response.status_code}: {response.text[:200]}")
    content = response.json()["choices"][0]["message"].get("content") or ""
    try:
        return json.loads(content)
    except ValueError:
        raise ReviewError("the model's answer was not valid JSON (it may have been cut by the length limit)") from None


async def review_file(
    client: httpx.AsyncClient,
    base_url: str,
    file: FileDiff,
    checks: list[CheckFinding],
    language: str | None,
) -> FileVerdict:
    tool_lines = "\n".join(f"- line {c.line}: [{c.source}] {c.title}" for c in checks) or "none"
    user = f"File: {file.path} ({file.status})\nTool findings:\n{tool_lines}\n\nDiff:\n{file.numbered()}"
    if language:
        # Small models follow the last instruction best; the system prompt alone was ignored.
        user += f"\n\n{LANGUAGE_REMINDERS.get(language, f'Write everything in {language}.')}"
    data = await _ask(
        client, base_url, [{"role": "system", "content": _system(language)}, {"role": "user", "content": user}],
        FILE_SCHEMA, max_tokens=1500,
    )  # fmt: skip
    findings = []
    for item in data.get("findings", [])[:MAX_FINDINGS]:
        severity = item.get("severity") if item.get("severity") in SEVERITIES else "suggestion"
        line = item.get("line") if isinstance(item.get("line"), int) and item.get("line") > 0 else None
        findings.append(
            ModelFinding(
                severity=severity,
                line=line,
                title=str(item.get("title", "")).strip(),
                explanation=str(item.get("explanation", "")).strip(),
                old_code=str(item.get("old_code", "")),
                new_code=str(item.get("new_code", "")),
            )
        )
    return FileVerdict(summary=str(data.get("summary", "")).strip(), findings=[f for f in findings if f.title])


async def overview(client: httpx.AsyncClient, base_url: str, summaries: list[tuple[str, str]], language: str | None) -> str:
    reply = f" Write in {language}." if language else ""
    listing = "\n".join(f"- {path}: {summary}" for path, summary in summaries)
    data = await _ask(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "Summarize a code change for its author in 3-5 sentences: what it does overall, "
                "its main risk, and what to look at first." + reply,
            },
            {
                "role": "user",
                "content": f"Per-file summaries:\n{listing}"
                + (f"\n\n{LANGUAGE_REMINDERS.get(language, '')}" if language else ""),
            },
        ],
        OVERVIEW_SCHEMA,
        max_tokens=500,
    )
    return str(data.get("overview", "")).strip()
