"""ChatService: the request to the model and its streamed answer."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

import httpx

from meitapo import tomodel
from meitapo.agent import structured
from meitapo.agent.loops import SENTENCE_END, looping, repeating
from meitapo.agent.tools import STEP_SPECS
from meitapo.agent.workspace import Policy
from meitapo.app.chat.calls import _clean, _leaked_call, _written_calls
from meitapo.app.chat.models import (
    Chat,
    ChatError,
    Decision,
    Message,
    ToolCall,
    _Looped,
    _Narrated,
    _Repeat,
    _TooManyCalls,
    _id,
)
from meitapo.app.chat.notes import DELTA_INTERVAL, MAX_STEP_CALLS, RESTART_POLL, WORDS_MAX_TOKENS
from meitapo.app.chat.shaping import history
from meitapo.app.chat.support import NARRATED_CUT, _copied, _grew_past, _narrating, _probe, _stats

if TYPE_CHECKING:
    from meitapo.app.chat.service import ChatService


def _payload(self: ChatService, chat: Chat, policy: Policy | None, thinking: bool, choice: str | None) -> dict:
    """A step's request: the chat's history and the task's tools (the prefix the cache keys on)."""
    payload: dict = {
        "messages": history(chat, policy, self._language, self._about(), self._scope(chat), self._rules.get(chat.id, "")),
        "stream": True,
        "cache_prompt": True,
        "chat_template_kwargs": {"enable_thinking": thinking},
        "stream_options": {"include_usage": True},
    }
    if policy:
        payload["tools"] = STEP_SPECS + [tool.spec() for tool in self._mcp.get(chat.id, {}).values()]
        if choice:
            payload["tool_choice"] = choice
    if choice == "none" or not policy:
        payload["max_tokens"] = WORDS_MAX_TOKENS
    return payload


async def _stream(
    self: ChatService,
    chat: Chat,
    answer: Message,
    thinking: bool,
    watch_repeats: bool = True,
    choice: str | None = None,
    copies: bool = False,
) -> None:
    """One model reply into `answer`. `choice` is the tool choice: "auto" for a step (a
        tool call, or words that answer), "none" for the final words. The tools are always listed, so every
        request of a task shares the same prompt prefix and the cache holds.
        `watch_repeats`: stop an answer that starts like an earlier one; `copies`: one that
        has a whole sentence of an earlier one (`_copied`). Either is cut (`repeat`)."""
    policy = self._policy_for(chat.id)
    payload = self._payload(chat, policy, thinking, choice)
    pending_content: list[str] = []
    pending_reasoning: list[str] = []
    last_flush = 0.0

    def flush(force: bool = False) -> None:
        nonlocal last_flush
        now = time.monotonic()
        if not force and now - last_flush < DELTA_INTERVAL:
            return
        if pending_content or pending_reasoning:
            self.bus.publish(
                "delta",
                chat_id=chat.id,
                message_id=answer.id,
                content="".join(pending_content),
                reasoning="".join(pending_reasoning),
            )
            pending_content.clear()
            pending_reasoning.clear()
        last_flush = now

    # Answers to earlier requests: words said with a step of this one are part of its
    # answer (a refused call's words, said again as the answer, are no copy).
    at = next((i for i, m in enumerate(chat.messages) if m is answer), len(chat.messages))
    turn = max((i for i, m in enumerate(chat.messages[:at]) if m.role == "user"), default=0)
    said = [m.content for m in chat.messages[:turn] if m.role == "assistant" and m.content]
    narration = policy is not None and choice != "none"  # telling of calls needs calls to make
    earlier = {_probe(text) for text in said}
    earlier.discard("")
    said_flat = [" ".join(text.split()) for text in said]
    calls: dict[int, ToolCall] = {}
    try:
        base_url = self._base_url()
        if base_url is None:
            raise ChatError("the model stopped")
        async with self._client_factory() as client:
            for attempt in range(2):
                sent = tomodel.current().outgoing(payload, "step", chat.id)  # the obvious secrets hidden, the request noted
                async with client.stream("POST", f"{base_url}/v1/chat/completions", json=sent) as response:
                    if response.status_code != 200:
                        body = (await response.aread()).decode(errors="replace")[:300]
                        if not attempt and structured.too_long(response.status_code, body) and self._shorten_if_full(chat, True):
                            # The prompt outgrew the context (a big write since the last
                            # step): shortened, sent again; never a task ended by it.
                            payload["messages"] = history(
                                chat, policy, self._language, self._about(), self._scope(chat),
                                self._rules.get(chat.id, ""),
                            )  # fmt: skip
                            continue
                        raise ChatError(f"model server answered HTTP {response.status_code}: {body}")
                    finished = False  # the server said the answer ended: [DONE] or a finish_reason
                    async for line in response.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        data = line[6:].strip()
                        if data == "[DONE]":
                            finished = True
                            break
                        chunk = json.loads(data)
                        if chunk.get("error"):
                            # The server failed on the way, after it answered 200: what was written is a piece.
                            failure = chunk["error"]
                            raise ChatError(str(failure.get("message") if isinstance(failure, dict) else failure)[:300])
                        for part_of in chunk.get("choices") or []:
                            finished = finished or bool(part_of.get("finish_reason"))
                            delta = part_of.get("delta") or {}
                            if delta.get("content"):
                                answer.content += delta["content"]
                                pending_content.append(delta["content"])
                                if watch_repeats and _probe(answer.content) in earlier:
                                    raise _Repeat
                                # A sentence ended in this piece (its end may be the piece's first space).
                                ended = SENTENCE_END.search(answer.content[-len(delta["content"]) - 1 :])
                                if ended and copies and _copied(answer.content, said_flat):
                                    raise _Repeat("copied")
                                cut = looping(answer.content) if ended else None
                                if cut is None and _grew_past(answer.content, delta["content"]):
                                    cut = repeating(answer.content)
                                if cut is not None:
                                    answer.content = answer.content[:cut].rstrip()
                                    raise _Looped
                                told = _narrating(answer.content, NARRATED_CUT) if ended and narration and not calls else None
                                if told is not None:
                                    answer.content = answer.content[:told].rstrip()
                                    raise _Narrated
                            if delta.get("reasoning_content"):
                                answer.reasoning += delta["reasoning_content"]
                                pending_reasoning.append(delta["reasoning_content"])
                                if _grew_past(answer.reasoning, delta["reasoning_content"]):
                                    cut = repeating(answer.reasoning)
                                    if cut is not None:
                                        answer.reasoning = answer.reasoning[:cut].rstrip()
                                        raise _Looped
                            if part_of.get("finish_reason") == "length":
                                answer.kind, answer.detail = "cut", {"reason": "length"}
                            for part in delta.get("tool_calls") or []:
                                if part.get("index", 0) >= MAX_STEP_CALLS:
                                    raise _TooManyCalls
                                call = calls.setdefault(part.get("index", 0), ToolCall(id="", name=""))
                                call.id = part.get("id") or call.id
                                function = part.get("function") or {}
                                call.name += function.get("name") or ""
                                piece = function.get("arguments") or ""
                                call.arguments += piece
                                if piece and _grew_past(call.arguments, piece):
                                    cut = repeating(call.arguments, whole=True)
                                    if cut is not None:
                                        call.arguments = call.arguments[:cut]  # not run: LOOP_CALL
                                        raise _Looped
                        if chunk.get("timings"):
                            answer.stats = _stats(chunk["timings"])
                        flush()
                    if not finished:
                        # The connection closed with neither: the server died, or the computer slept.
                        raise ChatError("the model's answer was cut off: the server closed the stream before the end")
                break
        if copies and _copied(answer.content + "\n", said_flat):  # its last sentence, now finished
            raise _Repeat("copied")
        leaked = _leaked_call(answer.content) if policy and choice != "none" and not calls else None
        if leaked is not None:
            # A call written as text (the server did not parse the model's format): made.
            name, arguments = leaked
            calls[0] = ToolCall(id="", name=name, arguments=json.dumps(arguments, ensure_ascii=False))
            answer.content = ""
        for index in sorted(calls):
            call = calls[index]
            call.id = call.id or _id()
            answer.tool_calls.append(call)
        answer.status = "done"
        told = _narrating(answer.content) if narration and not answer.tool_calls else None
        if told is not None and not _written_calls(answer.content):
            answer.content = answer.content[:told].rstrip()
            answer.kind, answer.detail = "cut", {"reason": "narrated"}
    except asyncio.CancelledError:
        answer.status = "stopped"
        raise
    except _Repeat as repeat:
        answer.status, answer.repeat = "stopped", True
        if repeat.args:
            answer.detail = {"repeat": repeat.args[0]}
    except _TooManyCalls:
        answer.status, answer.kind, answer.detail = "done", "cut", {"reason": "calls"}
        for index in sorted(calls):
            calls[index].id = calls[index].id or _id()
        answer.tool_calls += [calls[i] for i in sorted(calls) if calls[i].name]
    except _Narrated:
        answer.status, answer.kind, answer.detail = "done", "cut", {"reason": "narrated"}
    except _Looped:
        # Small models fall into a loop and repeat a paragraph until the context ends
        # (Qwen3 1.7B: one answer, forever). What came before the loop is the answer.
        answer.status, answer.kind, answer.detail = "done", "cut", {"reason": "loop"}
        answer.tool_calls += [calls[i] for i in sorted(calls) if calls[i].name]
    except (httpx.HTTPError, ChatError, ValueError) as exc:
        answer.status = "error"
        answer.error = str(exc) or type(exc).__name__
    finally:
        flush(force=True)
        if answer.content:
            if any(name == "answer" for _, _, name, _ in _written_calls(structured.without_thoughts(answer.content))):
                answer.detail = {**answer.detail, "wrote": "answer"}  # an `answer` call as text: the work is over
            answer.content = _clean(answer.content)
        self._save(chat)
        self._publish_message(chat, answer)


def _policy_for(self: ChatService, chat_id: str) -> Policy | None:
    if self._policy is None:
        return None
    chat = self._chats.get(chat_id)
    found = self._project_of(chat) if chat is not None else None
    base = Path(found[0].path) if found is not None else None
    return replace(
        self._policy(), granted_once=frozenset(self._granted.get(chat_id, ())), base=base,
        start=self._starts.get(chat_id),
    )  # fmt: skip


async def _ask(self: ChatService, chat: Chat, answer: Message, call: ToolCall) -> Decision:
    """Show the request in the chat and wait for the user's decision. For changes and
        commands, "always" means: allow everything else in this task without asking. The
        call keeps who allowed it (`ToolCall.approved`)."""
    acting = call.change is not None or call.command is not None or call.web is not None or call.mcp is not None
    if self._auto_decide is not None:
        decision = self._auto_decide(call)
    elif acting and chat.id in self._auto_approve:
        call.approved = "task"
        return "approve"
    else:
        call.status = "awaiting"
        self._save(chat)
        self._publish_message(chat, answer)
        future: asyncio.Future[Decision] = asyncio.get_running_loop().create_future()
        self._approvals[call.id] = future
        before = self._stage(chat, "waiting")  # the queue waits too: see app/tasks.py
        try:
            decision = await future
            while self._restarting:  # answered while the model starts again: on once it is back
                await asyncio.sleep(RESTART_POLL)
        finally:
            self._approvals.pop(call.id, None)
            self._stage(chat, before)
        if acting and decision == "always":
            self._auto_approve.add(chat.id)
    if decision != "reject":
        call.approved = "once" if decision == "approve" else "task" if acting and decision == "always" else "always"
    return decision


def _rule_scope(self: ChatService, chat: Chat, place: Path, policy: Policy) -> Path | None:
    """Where a rule made from a command card counts: the chat's project when the command
        ran in it, else the folder it ran in (after any `cd`), in the home folder or not
        (/tmp/scratch); None (everywhere) only for the home folder or the disk's root, where a
        rule for one folder would mean every folder anyway."""
    found = self._project_of(chat)
    project = Path(found[0].path).resolve() if found is not None else None
    folder = project if project is not None and (place == project or project in place.parents) else place
    if folder == policy.home or folder == Path(folder.anchor):
        return None
    return folder


def _finish(self: ChatService, chat: Chat, answer: Message, call: ToolCall, status: str, output: str) -> None:
    call.status, call.output = status, output  # type: ignore[assignment]
    self._save(chat)
    self._publish_message(chat, answer)
