"""The reviewer: a stronger model that judges the main model's work (decision 55).

The planner picks it from the installed models (`choose_reviewer`). It is started only for
a review and stopped after it, so its memory is the user's the rest of the time. Beside
the main model when both fit; otherwise the main model makes way: its prompt cache is
saved to disk, it stops, the reviewer runs alone, and the main model comes back with the
cache restored, so the task goes on without reading its whole conversation again.

The main model's owner (the desktop runtime, `meitapo eval`) implements `MainServer`.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from meitapo.engines.server import LlamaServer
from meitapo.planner import ReviewerChoice


class Helper(BaseModel):
    """A helper model running now: where to ask it, and what it is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str
    model_id: str
    name: str
    quant: str
    context: int
    alongside: bool


class MainServer(Protocol):
    def pause(self) -> None:
        """Stop the main model for a while, keeping its prompt cache if it can."""

    def resume(self) -> None:
        """Start it again as it was, with the cache it kept."""


class ReviewerError(Exception):
    """The reviewer could not be started; the main model runs again (it reviews instead)."""


class Reviewer:
    def __init__(
        self, choice: ReviewerChoice, make_server: Callable[[ReviewerChoice], LlamaServer], main: MainServer
    ) -> None:
        self.choice = choice
        self._make_server = make_server  # an unstarted server for the reviewer
        self._main = main
        self._lock = threading.Lock()  # one review at a time

    @property
    def name(self) -> str:
        return self.choice.assignment.model_name

    @contextmanager
    def session(self) -> Iterator[Helper]:
        """The reviewer, running, for one review. On leaving: it stops, and the main model
        runs again if it made way. A reviewer that does not start: ReviewerError, with the
        main model running again."""
        a = self.choice.assignment
        with self._lock:
            paused = False
            server: LlamaServer | None = None
            try:
                if not self.choice.alongside:
                    self._main.pause()
                    paused = True
                server = self._make_server(self.choice)
                try:
                    server.start()
                except Exception as exc:
                    raise ReviewerError(f"{a.model_name} did not start: {exc}") from exc
                yield Helper(
                    base_url=server.base_url, model_id=a.model_id, name=a.model_name, quant=a.quant,
                    context=a.context, alongside=self.choice.alongside,
                )  # fmt: skip
            finally:
                try:
                    if server is not None:
                        server.stop()
                finally:  # a reviewer that does not end (stuck in a GPU driver) still gives the model back
                    if paused:
                        self._main.resume()
