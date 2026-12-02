"""Guided file tasks: the app leads, the model fills in one small piece at a time.

In a free tool loop a small model has to decide everything itself — what
next, when it is done, how to call a tool — and that is where it fails
(observed with Qwen3 1.7B: it announced the work and stopped, or listed a
folder and stopped). Asked one narrow question at a time, with the answer's
shape fixed, the same model does far better. So for "create/write ... in a
folder" requests:

    plan (JSON: folder, files and their purpose, a command to run)
      -> each file: write its whole content, in a fresh short context
      -> exact checks (syntax, classic mistakes) -> repair from the error, ≤ 2 times
      -> the user approves each file as a diff -> optionally the command

No step sees the chat history, so earlier refusals cannot be copied.
"""

from __future__ import annotations

import ast
import json
import re
from dataclasses import dataclass

import httpx

MAX_FILES = 8
REPAIRS = 2

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "folder": {"type": "string"},
        "files": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_FILES,
            "items": {
                "type": "object",
                "properties": {"path": {"type": "string"}, "purpose": {"type": "string"}},
                "required": ["path", "purpose"],
            },
        },
        "run": {"type": "string"},
    },
    "required": ["folder", "files", "run"],
}

# Asked to make something new in a place: a creating verb plus a path or a file word.
_CREATE = re.compile(
    r"\b(напиши|написати|створи|створити|згенеруй|зроби|зробити|write|create|generate|make|build|implement|scaffold)\w*",
    re.IGNORECASE,
)
_PLACE = re.compile(r"[/~]|\.\w{1,5}\b|файл|тек|папк|каталог|директор|\bfile|\bfolder|\bdirectory", re.IGNORECASE)


def wants_new_files(request: str) -> bool:
    return bool(_CREATE.search(request) and _PLACE.search(request))


@dataclass(frozen=True)
class PlannedFile:
    path: str
    purpose: str


@dataclass(frozen=True)
class Plan:
    folder: str
    files: list[PlannedFile]
    run: str


class GuidedError(RuntimeError):
    pass


async def _complete(client: httpx.AsyncClient, base_url: str, messages: list[dict], max_tokens: int, schema: dict | None = None) -> str:
    payload: dict = {
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": max_tokens,
        "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if schema:
        payload["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
    try:
        response = await client.post(f"{base_url}/v1/chat/completions", json=payload)
        if response.status_code != 200:
            raise GuidedError(f"model server answered HTTP {response.status_code}: {response.text[:200]}")
        return response.json()["choices"][0]["message"].get("content") or ""
    except (httpx.HTTPError, ValueError, KeyError, IndexError) as exc:
        raise GuidedError(f"no usable answer from the model: {exc}") from exc


async def make_plan(client: httpx.AsyncClient, base_url: str, request: str, home: str, language: str | None) -> Plan:
    reply = f" Write the purposes in {language}." if language else ""
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You plan small software tasks. Given the user's request, answer with: folder — "
                f"the absolute folder to work in (the user's home is {home}); files — the few files to create, "
                "with paths relative to that folder and one sentence on each file's purpose; run — one shell "
                "command to try the result, or an empty string. Keep it minimal: the fewest files that do the "
                "job." + reply,
            },
            {"role": "user", "content": request},
        ],
        max_tokens=700,
        schema=PLAN_SCHEMA,
    )
    try:
        data = json.loads(text)
    except ValueError:
        raise GuidedError("the plan was not valid JSON") from None
    files = [
        PlannedFile(str(f["path"]).strip(), str(f["purpose"]).strip())
        for f in data.get("files", [])[:MAX_FILES]
        if str(f.get("path", "")).strip()
    ]
    if not files:
        raise GuidedError("the plan has no files")
    return Plan(folder=str(data.get("folder", "")).strip(), files=files, run=str(data.get("run", "")).strip())


def outline(plan: Plan) -> str:
    return "\n".join(f"- {f.path}: {f.purpose}" for f in plan.files)


def strip_fences(text: str) -> str:
    """Models wrap code in ``` fences despite being told not to; keep what is inside."""
    match = re.search(r"```[\w+.-]*\n(.*?)```", text, re.DOTALL)
    body = match.group(1) if match else text
    return body.strip("\n") + "\n"


async def write_file(client: httpx.AsyncClient, base_url: str, request: str, plan: Plan, file: PlannedFile) -> str:
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You write one complete source file. Reply with the file's content only, inside one "
                "code block. No explanations, no placeholders, no '...': the file must work as is.",
            },
            {
                "role": "user",
                "content": f"Task: {request}\nAll files of the project:\n{outline(plan)}\n\n"
                f"Write the complete content of {file.path} ({file.purpose}).",
            },
        ],
        max_tokens=3000,
    )
    return strip_fences(text)


async def repair_file(client: httpx.AsyncClient, base_url: str, file: PlannedFile, content: str, problem: str) -> str:
    text = await _complete(
        client,
        base_url,
        [
            {
                "role": "system",
                "content": "You fix one source file. Reply with the whole corrected file inside one code block, "
                "nothing else.",
            },
            {"role": "user", "content": f"File {file.path}:\n```\n{content}```\nProblem: {problem}\nFix it."},
        ],
        max_tokens=3000,
    )
    return strip_fences(text)


def problems(path: str, content: str) -> str | None:
    """An exact, model-readable description of what is wrong, or None."""
    if not content.strip():
        return "the file is empty"
    if "..." in content and path.endswith(".py") and re.search(r"^\s*\.\.\.\s*$", content, re.M):
        return "the file contains '...' placeholders instead of code"
    if path.endswith(".py"):
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            return f"syntax error at line {exc.lineno}: {exc.msg}"
        for node in ast.walk(tree):
            if isinstance(node, ast.ExceptHandler) and node.type is None:
                return f"line {node.lineno}: bare `except:` catches everything; catch specific exceptions"
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for default in node.args.defaults:
                    if isinstance(default, (ast.List, ast.Dict, ast.Set)):
                        return f"line {default.lineno}: mutable default argument in {node.name}(); use None"
    elif path.endswith(".json"):
        try:
            json.loads(content)
        except ValueError as exc:
            return f"invalid JSON: {exc}"
    return None


def target_path(plan: Plan, file: PlannedFile) -> str:
    """Where a planned file goes: its own absolute path, or inside the plan's folder."""
    if file.path.startswith(("/", "~")):
        return file.path
    return f"{(plan.folder or '~').rstrip('/')}/{file.path}"
