"""A scripted model for agent tests: it answers with prepared replies, in order.

Steps of the agent loop are streamed (SSE); the guided flow's narrow questions (plan,
file, diagnosis) are plain JSON completions. `run_task` runs one request through a real
ChatService with every request approved (or `decide`d) and returns the chat and what the model was sent.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from pathlib import Path

import httpx

from meitapo.agent import sandbox
from meitapo.agent.changes import ChangeLog
from meitapo.agent.hooks import Hook
from meitapo.agent.mcp import McpHub
from meitapo.agent.permissions import CommandRule
from meitapo.agent.workspace import Policy, Workspace
from meitapo.app.chat import Chat, ChatService, Decision, Message
from meitapo.app.events import EventBus
from meitapo.app.reviewer import Helper
from meitapo.running import Watcher


def sse(*deltas: dict) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': d}]})}\n\n" for d in deltas]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def call(name: str, arguments: dict | str) -> dict:
    """A streamed tool call; `arguments` as a string is sent as is (for broken JSON)."""
    raw = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"tool_calls": [{"index": 0, "id": "call1", "function": {"name": name, "arguments": raw}}]}


def words(text: str) -> bytes:
    return sse({"content": text})


def cut(content: str = "", reasoning: str = "", used: int = 0) -> dict:
    """A narrow answer cut off at the length limit, as the server sends it: what was
    written so far, the reasoning that ate the budget (gpt-oss), and the tokens used."""
    message = {"content": content, "reasoning_content": reasoning}
    return {"choices": [{"message": message, "finish_reason": "length"}], "usage": {"completion_tokens": used}}


class Model:
    """`guided` replies are the answer's text, a whole response body (a dict, see `cut`), or
    the server's response itself (an error)."""

    def __init__(
        self, steps: Iterable[bytes], guided: Iterable[str | dict | httpx.Response] = (), contracts: Iterable[str] = (),
        usages: Iterable[str] = (),
    ) -> None:
        self.steps, self.guided = list(steps), list(guided)
        # The task contract's request (agent/contract.py) is answered from here, apart from the
        # other narrow questions; none scripted: no usable contract, the work goes on without.
        self.contracts = list(contracts)
        # A library's usage script (guided.usage_script), the same way: none scripted, none written.
        self.usages = list(usages)
        self.requests: list[dict] = []
        self.hosts: list[str] = []  # which server each request went to (the model, a reviewer)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        self.hosts.append(request.url.host)
        if body.get("stream"):
            step = self.steps.pop(0)
            if callable(step):  # something happens while the model "writes": then its reply
                step = step()
            return step if isinstance(step, httpx.Response) else httpx.Response(200, content=step)
        schema = body.get("response_format", {}).get("json_schema", {}).get("schema", {})
        if "done_when" in schema.get("properties", {}):
            reply: str | dict | httpx.Response = self.contracts.pop(0) if self.contracts else "{}"
        elif "script" in schema.get("properties", {}):
            reply = json.dumps({"script": self.usages.pop(0) if self.usages else ""})
        else:
            reply = self.guided.pop(0)
        if isinstance(reply, httpx.Response):
            return reply
        if isinstance(reply, dict):
            return httpx.Response(200, json=reply)
        return httpx.Response(200, json={"choices": [{"message": {"content": reply}}]})

    @property
    def stepped(self) -> list[dict]:
        """The agent loop's requests (streamed), in order."""
        return [r for r in self.requests if r.get("stream")]


def run_task(
    home: Path, tmp_path: Path, request: str, steps: Iterable[bytes], guided: Iterable[str | dict | httpx.Response] = (),
    trusted: Iterable[tuple[str, str]] = (("project", "auto"),),
    internet: Callable[[httpx.Request], httpx.Response] | None = None, decide: Decision = "approve",
    earlier: Iterable[Message] = (), about: str = "", chat: Callable[[ChatService], Chat] | None = None,
    instructions: str = "", context: int = 0, supervise: bool = False, rules: list[CommandRule] | None = None,
    mcp_hub: McpHub | None = None, kept_tools: list[tuple[str, str]] | None = None,
    reviewer: Callable[[], AbstractContextManager[Helper | None]] | None = None, contracts: Iterable[str] = (),
    hooks: Iterable[Hook] = (), usages: Iterable[str] = (),
    sandbox_probe: Callable[[], sandbox.Probe] | None = None, containers: Watcher | None = None,
) -> tuple[Chat, Model]:  # fmt: skip
    """`earlier`: messages already in the chat; `about`: what the app says about the model;
    `chat`: makes the chat to send in (a project's), else a new chat of its own;
    `instructions`: the user's own (settings); `context`: the model's context size;
    `supervise`: review the work (the app does; off by default, as most tests script no review);
    `rules`: the user's command rules (rules kept from a command card are added to it);
    `mcp_hub`: MCP servers (agent/mcp.py), `kept_tools`: tools the user allows "always" from a card;
    `reviewer`: a stronger model's review session (app/reviewer.py); `contracts`: the
    task contracts the model gives (JSON), in order; `hooks`: the user's (agent/hooks.py);
    `usages`: the usage scripts the model writes for a library it built, in order; `sandbox_probe`:
    whether commands run in a sandbox (agent/sandbox.py; the tests' default is none); `containers`:
    looks at the project's containers (running.py; the tests' default looks at none)."""
    model = Model(steps, guided, contracts, usages)
    rules = rules if rules is not None else []
    policy = Policy(
        home=home,
        trusted=tuple(Workspace(path=str(home / p), access=a) for p, a in trusted),
        private=(home / ".local" / "share" / "meitapo",),
    )
    service = ChatService(
        EventBus(), lambda: "http://model", root=tmp_path / "chats",
        client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(model)),
        policy=lambda: policy, changes=ChangeLog(tmp_path / "changes"), language="Ukrainian",
        auto_decide=lambda call: decide,
        web_client=lambda: httpx.Client(transport=httpx.MockTransport(internet or _offline)),
        about=lambda: about, user_instructions=lambda: instructions, context=lambda: context,
        supervise=supervise, command_rules=lambda: rules, keep_rules=rules.extend, mcp_hub=mcp_hub,
        keep_mcp_tool=lambda server, tool: (kept_tools if kept_tools is not None else []).append((server, tool)),
        reviewer=reviewer, hooks=lambda: tuple(hooks), sandbox_probe=sandbox_probe, containers=containers,
    )  # fmt: skip

    async def scenario() -> Chat:
        target = chat(service) if chat else service.create()
        target.messages += list(earlier)
        service.send(target.id, request)
        await asyncio.wait_for(service.wait(target.id), 20)
        return target

    return asyncio.run(scenario()), model


def _offline(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("tests never touch the network", request=request)
