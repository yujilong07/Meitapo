"""Chats: history that persists between launches, and streaming answers.

Every request sends the whole conversation, unchanged, followed by the new
message. llama-server then finds the shared prefix in its prompt cache and
processes only the new tokens — on a slow CPU, seconds instead of minutes.
So history is append-only: earlier messages are never rewritten.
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

from meitapo.app.events import EventBus
from meitapo.paths import data_dir

DELTA_INTERVAL = 0.05  # batch streamed text into UI events at most 20 times a second
TITLE_LENGTH = 48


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


class Message(BaseModel):
    id: str = Field(default_factory=_id)
    role: Literal["user", "assistant"]
    content: str = ""
    reasoning: str = ""  # a thinking model's reasoning, shown folded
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


class ChatService:
    def __init__(
        self,
        bus: EventBus,
        base_url: Callable[[], str | None],
        root: Path | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.bus = bus
        self._base_url = base_url  # the model server, or None while it is not ready
        self.root = root or data_dir() / "chats"
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=None)))
        self._chats: dict[str, Chat] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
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
        """Add the user's message and start streaming the answer (returns at once)."""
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
        chat.updated = _now()
        self._save(chat)
        self.bus.publish("chat", chat=chat.model_dump(mode="json"))
        self.bus.publish("chats", chats=self.list())
        self._tasks[chat_id] = asyncio.get_running_loop().create_task(self._stream(chat, answer, thinking))
        return answer

    def stop(self, chat_id: str) -> None:
        task = self._tasks.get(chat_id)
        if task and not task.done():
            task.cancel()

    # -- streaming ------------------------------------------------------------

    async def _stream(self, chat: Chat, answer: Message, thinking: bool) -> None:
        history = [{"role": m.role, "content": m.content} for m in chat.messages if m is not answer and m.content]
        payload = {
            "messages": history,
            "stream": True,
            "cache_prompt": True,
            "chat_template_kwargs": {"enable_thinking": thinking},
            "stream_options": {"include_usage": True},
        }
        pending_content, pending_reasoning = [], []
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
                        if chunk.get("timings"):
                            answer.stats = _stats(chunk["timings"])
                        flush()
            answer.status = "done"
        except asyncio.CancelledError:
            answer.status = "stopped"
        except (httpx.HTTPError, ChatError, ValueError) as exc:
            answer.status = "error"
            answer.error = str(exc) or type(exc).__name__
        finally:
            flush(force=True)
            chat.updated = _now()
            self._save(chat)
            self.bus.publish("message", chat_id=chat.id, message=answer.model_dump(mode="json"))
            self.bus.publish("chats", chats=self.list())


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
