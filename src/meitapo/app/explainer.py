"""Commits explained by the model: the answer streamed to the window, one at a time, and a commit's kept
(a commit never changes; the changes not committed do, so theirs is not kept). What the model is given
is meitapo/explain.py. The output of a program is explained the same way, on the user's press and not kept."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable, Coroutine, Mapping
from pathlib import Path
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field

from meitapo import redact, tomodel
from meitapo.agent.loops import SENTENCE_END, looping, repeating
from meitapo.agent.structured import too_long, without_thoughts
from meitapo.app.events import EventBus
from meitapo.errors import Refusal
from meitapo.explain import ASKED, LOG_ROOM, log_messages, request, tail
from meitapo.files import write_whole
from meitapo.history import Detail, HistoryError, is_hash
from meitapo.paths import data_dir

log = logging.getLogger(__name__)

INTERVAL = 0.15  # seconds between two looks of the window at the answer as it grows
WORKING = "working"  # what is explained when it is the changes not committed


class ExplainError(Refusal):
    pass


class LeftOut(BaseModel):
    path: str
    why: str  # meitapo/explain.py WHY


class Explanation(BaseModel):
    project: str
    what: str  # a commit's hash, or WORKING
    language: str
    model: str
    status: Literal["waiting", "writing", "done", "stopped", "error"] = "waiting"
    text: str = ""
    cut: Literal["", "length", "loop"] = ""  # why the answer is not whole
    read: int = 0  # files whose diff the model got whole
    partly: list[str] = []  # got only the beginning of
    left_out: list[LeftOut] = []  # got nothing of
    error_code: str | None = None  # what the interface says (refusal.<code>)
    error: str | None = None
    digest: str = ""  # of what was read: the changes not committed move on
    stale: bool = False
    created: float = Field(default_factory=time.time)


def _digest(found: Detail) -> str:
    return hashlib.sha256(found.model_dump_json().encode()).hexdigest()


class Explainer:
    def __init__(
        self,
        bus: EventBus,
        base_url: Callable[[], str | None],
        model: Callable[[], tuple[str, int]],  # the running model's name and context size
        root: Path | None = None,
        client_factory: Callable[[], httpx.AsyncClient] | None = None,
    ) -> None:
        self.bus = bus
        self._base_url = base_url
        self._model = model
        self.root = root or data_dir() / "explanations"
        self._client_factory = client_factory or (lambda: httpx.AsyncClient(timeout=httpx.Timeout(10.0, read=1800.0)))
        self._known: dict[tuple[str, str], Explanation] = {}
        self._tasks: dict[tuple[str, str], asyncio.Task[None]] = {}
        self._turn = asyncio.Lock()  # one model writes one at a time; the others wait, and say so

    def get(self, project: str, what: str, language: str, now: Detail | None = None) -> Explanation | None:
        """The explanation as it is: being written, or written before. `now`: the changes not committed as
        they are, to say when they moved on since."""
        found = self._known.get((project, what))
        if found is None or found.language != language:
            found = self._kept(project, what, language)
        if found is not None and now is not None:
            found.stale = found.digest != _digest(now)  # on the one being written too: its next event says it
        return found

    def start(
        self, project: str, what: str, found: Detail, language: str, again: bool = False,
        now: Callable[[], Detail] | None = None,
    ) -> Explanation:  # fmt: skip
        """Explain `found`, unless it is being explained, or was (and `again` is not asked). On the event loop.
        `now` reads the changes not committed again, to say when they moved on while it was written."""
        key = (project, what)
        task = self._tasks.get(key)
        if task is not None and not task.done():
            return self._known[key]
        if not again:
            before = self.get(project, what, language, None if found.hash else found)
            if before is not None and before.status == "done" and not before.stale:
                self._known[key] = before
                return before
        if self._base_url() is None:
            raise ExplainError("the model is not ready yet", "model.not_ready")
        made = Explanation(
            project=project, what=what, language=language, model=self._model()[0], digest=_digest(found),
        )  # fmt: skip
        self._known[key] = made
        self._publish(made)
        task = asyncio.get_running_loop().create_task(self._run(made, found, now))
        task.add_done_callback(lambda _: self._ended(made))
        self._tasks[key] = task
        return made

    def log_room(self) -> int:
        """How many characters of an output the running model has room for (the same share of its context as a
        diff); a fixed number when no model runs."""
        return self._model()[1] // 2 * 3 if self._base_url() is not None else LOG_ROOM

    def start_log(self, project: str, what: str, kind: str, name: str, log: str, language: str) -> Explanation:
        """Explain the output of a program: `log` is what the user was shown before it went, `kind` and `name` what it
        is the output of (a container, a preview). Not kept, and not asked again by itself: a log moves on. On the event loop."""
        key = (project, what)
        task = self._tasks.get(key)
        if task is not None and not task.done():
            return self._known[key]
        if self._base_url() is None:
            raise ExplainError("the model is not ready yet", "model.not_ready")
        made = Explanation(
            project=project, what=what, language=language, model=self._model()[0],
            digest=hashlib.sha256(log.encode()).hexdigest(),
        )  # fmt: skip
        self._known[key] = made
        self._publish(made)
        task = asyncio.get_running_loop().create_task(self._run_log(made, kind, name, log))
        task.add_done_callback(lambda _: self._ended(made))
        self._tasks[key] = task
        return made

    async def settled(self, project: str, what: str) -> None:
        if task := self._tasks.get((project, what)):
            await asyncio.gather(task, return_exceptions=True)

    def stop(self, project: str, what: str) -> None:
        task = self._tasks.get((project, what))
        if task is not None and not task.done():
            task.cancel()

    # -- writing ---------------------------------------------------------------------------------

    async def _run(self, made: Explanation, found: Detail, now: Callable[[], Detail] | None) -> None:
        async def work() -> None:
            async with self._turn:
                await self._write(made, found)
            if now is not None:
                try:
                    made.stale = _digest(await asyncio.to_thread(now)) != made.digest
                except (HistoryError, OSError):
                    pass  # they cannot be read: the window says so where it reads them
            made.status = "done"
            self._keep(made, found)

        await self._guarded(made, work())

    async def _run_log(self, made: Explanation, kind: str, name: str, log: str) -> None:
        async def work() -> None:
            hidden = tomodel.current().shown(log)[0]  # before it is cut: a key's first line may be in the part cut off
            before: dict[str, int] = {}  # what is hidden in the part that goes, for the note

            def make(room: int) -> list[dict]:
                part = tail(hidden, room)[0]
                before.clear()
                before.update(redact.count_hidden(part))
                return log_messages(kind, name, part, made.language)

            async with self._turn:
                await self._ask(made, make, "log", before)
            made.status = "done"

        await self._guarded(made, work())

    async def _guarded(self, made: Explanation, work: Coroutine[Any, Any, None]) -> None:
        try:
            await work
        except asyncio.CancelledError:
            made.status = "stopped"
        except ExplainError as exc:
            made.status, made.error_code, made.error = "error", exc.code, str(exc)
        except Exception as exc:  # never left "writing" with nothing writing
            if not isinstance(exc, (httpx.HTTPError, ValueError)):
                log.exception("explaining %s failed", made.what)
            made.status, made.error_code, made.error = "error", "explain.failed", f"{type(exc).__name__}: {exc}"

    def _ended(self, made: Explanation) -> None:
        if made.status in ("waiting", "writing"):  # stopped before it began
            made.status = "stopped"
        self._publish(made)

    async def _write(self, made: Explanation, found: Detail) -> None:
        def make(room: int) -> list[dict]:
            asked, given = request(found, made.language, room)
            made.read = sum(1 for g in given if g.patch and not g.cut)
            made.partly = [g.file.path for g in given if g.patch and g.cut]
            made.left_out = [LeftOut(path=g.file.path, why=g.why) for g in given if g.why]
            return asked

        await self._ask(made, make, "explain")

    async def _ask(
        self, made: Explanation, make: Callable[[int], list[dict]], purpose: str, before: Mapping[str, int] | None = None
    ) -> None:
        """Ask the model, streaming: `make(room)` builds the request for `room` characters of what is explained, and
        again with half when the server finds it too long."""
        base_url = self._base_url()
        if base_url is None:
            raise ExplainError("the model is not ready yet", "model.not_ready")
        made.model, context = self._model()  # the one that writes it: it may have waited its turn
        room = context // 2 * 3  # half the context for what is explained, at about three characters a token
        async with self._client_factory() as client:
            for attempt in range(2):
                payload = {
                    "messages": make(room),
                    "stream": True,
                    "max_tokens": max(512, min(2048, context // 4)),
                    "cache_prompt": True,
                    "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "low"},
                }
                async with client.stream(
                    "POST", f"{base_url}/v1/chat/completions", json=tomodel.current().outgoing(payload, purpose, before=before)
                ) as response:
                    if response.status_code == 200:
                        await self._read(response, made)
                        break
                    body = (await response.aread()).decode(errors="replace")[:300]
                    if not attempt and too_long(response.status_code, body):
                        room //= 2  # more tokens a character than guessed (not English, say)
                        continue
                    raise ExplainError(f"model server answered HTTP {response.status_code}: {body}", "explain.failed")
        if not made.text:
            raise ExplainError("the model answered with nothing", "explain.empty")

    async def _read(self, response: httpx.Response, made: Explanation) -> None:
        raw, shown, ended = "", 0.0, False

        def looped() -> bool:
            cut = repeating(made.text)
            if cut is None:
                return False
            made.text, made.cut = made.text[:cut].rstrip(), "loop"
            return True

        async for line in response.aiter_lines():
            if not line.startswith("data: "):
                continue
            data = line[6:].strip()
            if data == "[DONE]":
                ended = True
                break
            chunk = json.loads(data)
            if failed := chunk.get("error"):
                raise ExplainError(f"the model server broke off: {str(failed)[:300]}", "explain.failed")
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                if delta.get("content") or delta.get("reasoning_content"):
                    made.status = "writing"
                piece = delta.get("content") or ""
                raw += piece
                if reason := choice.get("finish_reason"):
                    ended = True
                    if reason == "length":
                        made.cut = "length"
                text = without_thoughts(raw)
                made.text = text.strip()
                # Each sentence as it ends, as in the chat: a list's point said again is one too short
                # for the check by characters.
                if piece and SENTENCE_END.search(text[-len(piece) - 1 :]) and (cut := looping(text)) is not None:
                    made.text, made.cut = text[:cut].strip(), "loop"
                    return
            if time.monotonic() - shown >= INTERVAL:
                if looped():
                    return
                shown = time.monotonic()
                self._publish(made)
        if not looped() and not ended:  # half an answer is not the commit's explanation
            raise ExplainError("the model server broke off in the middle of the answer", "explain.failed")

    # -- kept ------------------------------------------------------------------------------------

    def _path(self, what: str, language: str) -> Path | None:
        """Where a commit's explanation is kept: only a full hash and a known language name a file."""
        return self.root / f"{what}.{language}.json" if is_hash(what) and language in ASKED else None

    def _kept(self, project: str, what: str, language: str) -> Explanation | None:
        path = self._path(what, language)
        if path is None:
            return None
        try:
            kept = Explanation.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return kept.model_copy(update={"project": project})

    def _keep(self, made: Explanation, found: Detail) -> None:
        path = self._path(found.hash, made.language)
        if path is not None:
            write_whole(path, made.model_dump_json())

    def _publish(self, made: Explanation) -> None:
        self.bus.publish("explanation", explanation=made.model_dump(mode="json"))
