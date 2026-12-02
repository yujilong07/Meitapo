"""Chats: history that persists between launches, streaming answers, and the
agent loop that lets the model use tools on the folders the user shared.

Every request sends the whole conversation, unchanged, followed by what is
new. llama-server then finds the shared prefix in its prompt cache and
processes only the new tokens — on a slow CPU, seconds instead of minutes.
So history is append-only: earlier messages are never rewritten, and a tool
result is added after the call, never edited into it.

One user message can take several model calls:
    model answers ──► calls tools? ──no──► done
                          │yes
                          ▼
         read tools run; write tools wait for the user's approval
                          │
                          └──► results appended ──► model continues
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from meitapo.agent.changes import ChangeError, ChangeLog
from meitapo.agent.tools import TOOL_SPECS, Toolbox, system_prompt
from meitapo.agent.workspace import Workspace
from meitapo.app.events import EventBus
from meitapo.paths import data_dir

DELTA_INTERVAL = 0.05  # batch streamed text into UI events at most 20 times a second
TITLE_LENGTH = 48
MAX_STEPS = 16  # model calls per user message, so a confused model cannot loop forever


def _now() -> float:
    return time.time()


def _id() -> str:
    return uuid.uuid4().hex[:12]


class Stats(BaseModel):
    prompt_tokens: int = 0  # processed for this answer
    cached_tokens: int = 0  # reused from the prompt cache
    generated_tokens: int = 0
    prefill_tps: float | None = None
    decode_tps: float | None = None
    context_used: int = 0  # tokens in the context after this answer


class ChangeView(BaseModel):
    """What the UI shows for a proposed file change."""

    id: str
    path: str
    diff: str
    added: int
    removed: int
    new_file: bool
    status: Literal["pending", "applied", "rejected", "undone"]


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: str = ""  # JSON, as the model wrote it
    status: Literal["running", "awaiting", "done", "error", "rejected"] = "running"
    output: str = ""  # what the model reads as the result
    change: ChangeView | None = None


class Message(BaseModel):
    id: str = Field(default_factory=_id)
    role: Literal["user", "assistant"]
    content: str = ""
    reasoning: str = ""  # a thinking model's reasoning, shown folded
    tool_calls: list[ToolCall] = []
    status: Literal["done", "streaming", "stopped", "error"] = "done"
    error: str | None = None
    stats: Stats | None = None
    created: float = Field(default_factory=_now)


class Chat(BaseModel):
    id: str = Field(default_factory=_id)
    title: str = ""
    messages: list[Message] = []
    created: float = Field(default_factory=_now)
    updated: float = Field(default_factory=_now)

    def summary(self) -> dict:
        return {"id": self.id, "title": self.title, "updated": self.updated, "messages": len(self.messages)}


class ChatError(RuntimeError):
    pass


def history(chat: Chat, workspaces: tuple[Workspace, ...]) -> list[dict]:
    """The conversation in OpenAI format. Pure function of the stored chat, so
    the same chat always produces the same prefix (and hits the cache)."""
    out: list[dict] = [{"role": "system", "content": system_prompt(workspaces)}] if workspaces else []
    for m in chat.messages:
        if m.role == "user":
            out.append({"role": "user", "content": m.content})
            continue
        if not m.content and not m.tool_calls:
            continue  # an answer that never started
        entry: dict = {"role": "assistant", "content": m.content}
        finished = [c for c in m.tool_calls if c.status != "running"]
        if finished:
            entry["tool_calls"] = [
                {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}} for c in finished
            ]
        out.append(entry)
        out += [{"role": "tool", "tool_call_id": c.id, "content": c.output} for c in finished]
    return out


class ChatService:
    def __init__(
        self,
        bus: EventBus,
        base_url: Callable[[], str | None],
        root: Path | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
        workspaces: Callable[[], tuple[Workspace, ...]] = lambda: (),
        changes: ChangeLog | None = None,
    ) -> None:
        self.bus = bus
        self._base_url = base_url  # the model server, or None while it is not ready
        self.root = root or data_dir() / "chats"
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None)))
        self._workspaces = workspaces
        self.changes = changes or ChangeLog()
        self._chats: dict[str, Chat] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._approvals: dict[str, asyncio.Future[bool]] = {}  # tool call id -> user's decision
        self._load()

    # -- storage --------------------------------------------------------------

    def _load(self) -> None:
        if not self.root.is_dir():
            return
        for path in self.root.glob("*.json"):
            try:
                chat = Chat.model_validate_json(path.read_text())
            except (OSError, ValueError):
                continue  # a damaged file must not stop the app
            for message in chat.messages:  # interrupted by a crash or quit
                if message.status == "streaming":
                    message.status = "stopped"
                for call in message.tool_calls:
                    if call.status in ("running", "awaiting"):
                        call.status, call.output = "rejected", "Interrupted before it ran."
            self._chats[chat.id] = chat

    def _save(self, chat: Chat) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.root / f"{chat.id}.tmp"
        tmp.write_text(chat.model_dump_json())
        tmp.replace(self.root / f"{chat.id}.json")

    # -- queries --------------------------------------------------------------

    def list(self) -> list[dict]:
        return [c.summary() for c in sorted(self._chats.values(), key=lambda c: c.updated, reverse=True)]

    def get(self, chat_id: str) -> Chat:
        try:
            return self._chats[chat_id]
        except KeyError:
            raise ChatError(f"no chat {chat_id}") from None

    def is_busy(self, chat_id: str) -> bool:
        task = self._tasks.get(chat_id)
        return task is not None and not task.done()

    # -- commands -------------------------------------------------------------

    def create(self) -> Chat:
        chat = Chat()
        self._chats[chat.id] = chat
        self._save(chat)
        self.bus.publish("chats", chats=self.list())
        return chat

    def delete(self, chat_id: str) -> None:
        self.stop(chat_id)
        self._chats.pop(chat_id, None)
        (self.root / f"{chat_id}.json").unlink(missing_ok=True)
        self.bus.publish("chats", chats=self.list())

    def send(self, chat_id: str, text: str, *, thinking: bool = False) -> Message:
        """Add the user's message and start the answer (returns at once)."""
        text = text.strip()
        if not text:
            raise ChatError("empty message")
        if self.is_busy(chat_id):
            raise ChatError("the model is still answering in this chat")
        if self._base_url() is None:
            raise ChatError("the model is not ready yet")
        chat = self.get(chat_id)
        chat.messages.append(Message(role="user", content=text))
        answer = Message(role="assistant", status="streaming")
        chat.messages.append(answer)
        if not chat.title:
            chat.title = text if len(text) <= TITLE_LENGTH else text[: TITLE_LENGTH - 1].rstrip() + "…"
        self._touch(chat)
        self.bus.publish("chats", chats=self.list())
        self._tasks[chat_id] = asyncio.get_running_loop().create_task(self._turn(chat, answer, thinking))
        return answer

    def stop(self, chat_id: str) -> None:
        task = self._tasks.get(chat_id)
        if task and not task.done():
            task.cancel()

    def decide(self, chat_id: str, call_id: str, approve: bool) -> None:
        """The user's answer to a proposed file change."""
        future = self._approvals.get(call_id)
        if future is None or future.done():
            raise ChatError("this change is not waiting for a decision")
        future.set_result(approve)

    def undo(self, chat_id: str, change_id: str) -> None:
        chat = self.get(chat_id)
        try:
            change = self.changes.undo(change_id)
        except ChangeError as exc:
            raise ChatError(str(exc)) from exc
        for message in chat.messages:
            for call in message.tool_calls:
                if call.change and call.change.id == change_id:
                    call.change = call.change.model_copy(update={"status": change.status})
                    self._save(chat)
                    self._publish_message(chat, message)

    # -- the agent loop -----------------------------------------------------------

    async def _turn(self, chat: Chat, answer: Message, thinking: bool) -> None:
        try:
            for step in range(MAX_STEPS):
                if step:
                    answer = Message(role="assistant", status="streaming")
                    chat.messages.append(answer)
                    self._touch(chat)
                await self._stream(chat, answer, thinking)
                if answer.status != "done" or not answer.tool_calls:
                    return
                await self._run_tools(chat, answer)
            chat.messages.append(Message(role="assistant", status="error", error=f"Stopped after {MAX_STEPS} steps."))
            self._touch(chat)
        except asyncio.CancelledError:
            pass  # stop pressed: _stream / _run_tools already recorded where it stopped
        finally:
            chat.updated = _now()
            self._save(chat)
            self.bus.publish("chats", chats=self.list())

    async def _stream(self, chat: Chat, answer: Message, thinking: bool) -> None:
        workspaces = self._workspaces()
        payload: dict = {
            "messages": history(chat, workspaces),
            "stream": True,
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": thinking},
            "stream_options": {"include_usage": True},
        }
        if workspaces:
            payload["tools"] = TOOL_SPECS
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

        calls: dict[int, ToolCall] = {}
        try:
            base_url = self._base_url()
            if base_url is None:
                raise ChatError("the model stopped")
            async with self._client_factory() as client:
                async with client.stream("POST", f"{base_url}/v1/chat/completions", json=payload) as response:
                    if response.status_code != 200:
                        body = (await response.aread()).decode(errors="replace")[:300]
                        raise ChatError(f"model server answered HTTP {response.status_code}: {body}")
                    async for line in response.aiter_lines():
                        if not line.startswith("data: "):
                            continue
                        data = line[6:].strip()
                        if data == "[DONE]":
                            break
                        chunk = json.loads(data)
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") or {}
                            if delta.get("content"):
                                answer.content += delta["content"]
                                pending_content.append(delta["content"])
                            if delta.get("reasoning_content"):
                                answer.reasoning += delta["reasoning_content"]
                                pending_reasoning.append(delta["reasoning_content"])
                            for part in delta.get("tool_calls") or []:
                                call = calls.setdefault(part.get("index", 0), ToolCall(id="", name=""))
                                call.id = part.get("id") or call.id
                                function = part.get("function") or {}
                                call.name += function.get("name") or ""
                                call.arguments += function.get("arguments") or ""
                        if chunk.get("timings"):
                            answer.stats = _stats(chunk["timings"])
                        flush()
            for index in sorted(calls):
                call = calls[index]
                call.id = call.id or _id()
                answer.tool_calls.append(call)
            answer.status = "done"
        except asyncio.CancelledError:
            answer.status = "stopped"
            raise
        except (httpx.HTTPError, ChatError, ValueError) as exc:
            answer.status = "error"
            answer.error = str(exc) or type(exc).__name__
        finally:
            flush(force=True)
            self._save(chat)
            self._publish_message(chat, answer)

    async def _run_tools(self, chat: Chat, answer: Message) -> None:
        toolbox = Toolbox(self._workspaces(), self.changes, chat.id)
        for call in answer.tool_calls:
            result = await asyncio.to_thread(toolbox.run, call.name, call.arguments)
            if result.change is None:
                call.output = result.output
                call.status = "error" if result.failed else "done"
                self._publish_message(chat, answer)
                continue
            change = result.change
            call.status = "awaiting"
            call.change = _view(change)
            self._save(chat)
            self._publish_message(chat, answer)
            future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
            self._approvals[call.id] = future
            try:
                approved = await future
            except asyncio.CancelledError:
                self.changes.reject(change.id)
                call.status, call.output = "rejected", "The user stopped the task."
                call.change = _view(self.changes.get(change.id))
                self._save(chat)
                self._publish_message(chat, answer)
                raise
            finally:
                self._approvals.pop(call.id, None)
            if approved:
                try:
                    applied = await asyncio.to_thread(self.changes.apply, change.id)
                    summary = applied.summary()
                    call.status = "done"
                    call.output = f"Applied to {applied.shown_path} (+{summary['added']} -{summary['removed']} lines)."
                except ChangeError as exc:
                    call.status, call.output = "error", f"Error: {exc}"
            else:
                self.changes.reject(change.id)
                call.status, call.output = "rejected", "The user rejected this change."
            call.change = _view(self.changes.get(change.id))
            self._save(chat)
            self._publish_message(chat, answer)

    # -- events ---------------------------------------------------------------------

    def _touch(self, chat: Chat) -> None:
        chat.updated = _now()
        self._save(chat)
        self.bus.publish("chat", chat=chat.model_dump(mode="json"))

    def _publish_message(self, chat: Chat, message: Message) -> None:
        self.bus.publish("message", chat_id=chat.id, message=message.model_dump(mode="json"))


def _view(change) -> ChangeView:
    summary = change.summary()
    return ChangeView(
        id=change.id,
        path=change.shown_path,
        diff=change.diff,
        added=summary["added"],
        removed=summary["removed"],
        new_file=summary["new_file"],
        status=change.status,
    )


def _stats(timings: dict) -> Stats:
    prompt = int(timings.get("prompt_n") or 0)
    cached = int(timings.get("cache_n") or 0)
    generated = int(timings.get("predicted_n") or 0)
    return Stats(
        prompt_tokens=prompt,
        cached_tokens=cached,
        generated_tokens=generated,
        prefill_tps=timings.get("prompt_per_second") if prompt else None,
        decode_tps=timings.get("predicted_per_second") if generated else None,
        context_used=prompt + cached + generated,
    )
