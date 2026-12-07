"""Fan-out of app events to the UI's WebSocket connections.

Publishing is safe from any thread (model downloads and engine start run in
worker threads); delivery happens on the web server's event loop.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from typing import Any

log = logging.getLogger(__name__)

QUEUE_LIMIT = 1000  # a stalled client loses old events instead of growing memory


class EventBus:
    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queues: set[asyncio.Queue[dict[str, Any]]] = set()
        self._listeners: list[tuple[str, Callable[[dict[str, Any]], None]]] = []
        self._sequence = 0

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def listen(self, kind: str, listener: Callable[[dict[str, Any]], None]) -> None:
        """Call `listener` with every event of this kind, on the server's event loop (a
        service reacting to another one: the queue starts when the model is ready)."""
        self._listeners.append((kind, listener))

    def publish(self, kind: str, **data: Any) -> None:
        event = {"type": kind, "ts": time.time(), **data}
        loop = self._loop
        if loop is None or loop.is_closed():
            return  # no UI yet: the UI fetches full state when it connects
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._fanout(event)
        else:
            loop.call_soon_threadsafe(self._fanout, event)

    def _fanout(self, event: dict[str, Any]) -> None:
        self._sequence += 1
        event = {**event, "seq": self._sequence}
        for queue in list(self._queues):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(event)
        for kind, listener in self._listeners:
            if kind == event["type"]:
                try:
                    listener(event)
                except Exception:  # one failing listener must not stop the events
                    log.exception("listener for %s failed", kind)

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(QUEUE_LIMIT)
        self._queues.add(queue)
        try:
            while True:
                yield await queue.get()
        finally:
            self._queues.discard(queue)
