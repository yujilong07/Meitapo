"""Everything that goes to the model: hidden, and written down (decision 120).

Every request to the model server passes `Gate.outgoing`: the obvious secrets in its messages are hidden
(redact.py) and the request is noted in a file of the user's own: when, what for, how big, how many secrets of which
kind were hidden. A refusal to show a project's secret file (decision 119) is noted too. The file never holds a
secret, nor the text of a message: the chat has the text, this is the account of what protection did.

The gate is one per app (`configure` at start); before it is configured it hides and keeps nothing, which is what
the tests get. Writing the note is best effort and comes after the hiding: a file that cannot be written never stops
a request.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from meitapo import redact

LIMIT = 2_000_000  # bytes of one file; then it becomes the older one and a new one starts


class Gate:
    def __init__(
        self, path: Path | None = None, known: Callable[[], Iterable[str]] = lambda: (), limit: int = LIMIT
    ) -> None:
        self._path, self._known, self._limit = path, known, limit
        self._lock = threading.Lock()

    def outgoing(self, payload: dict[str, Any], purpose: str, chat: str = "") -> dict[str, Any]:
        """A copy of the request with its messages hidden (the chat's own history is not changed), and a note of it."""
        try:
            known = tuple(self._known())
        except Exception:  # a settings file that cannot be read must not stop the request
            known = ()
        hidden: Counter[str] = Counter()
        chars = 0
        messages = []
        for message in payload.get("messages") or []:
            content = message.get("content")
            if isinstance(content, str):
                text, found = redact.hide(content, known)
                hidden.update(found)
                chars += len(text)
                messages.append(message if text == content else {**message, "content": text})
            elif isinstance(content, list):
                parts = []
                for part in content:
                    if isinstance(part, dict) and isinstance(part.get("text"), str):
                        text, found = redact.hide(part["text"], known)
                        hidden.update(found)
                        chars += len(text)
                        part = part if text == part["text"] else {**part, "text": text}
                    parts.append(part)
                messages.append({**message, "content": parts})
            else:
                messages.append(message)
        self._note(
            {
                "kind": "sent", "purpose": purpose, "chat": chat, "messages": len(messages), "chars": chars,
                "hidden": {kind.replace(" ", "_"): count for kind, count in hidden.items()},  # codes, not the stand-ins' words
            }
        )
        return {**payload, "messages": messages}

    def withheld(self, what: str, path: str, chat: str = "") -> None:
        """The model asked for a file whose content it never gets (`what`: "read", "write"); `path` as the model named it."""
        self._note({"kind": "withheld", "what": what, "path": path, "chat": chat})

    def entries(self, limit: int = 200, only_protected: bool = False) -> list[dict[str, Any]]:
        """The newest notes first. `only_protected`: those where something was hidden or kept back."""
        if self._path is None:
            return []
        found: list[dict[str, Any]] = []
        with self._lock:
            for path in (self._older(), self._path):
                try:
                    lines = path.read_text(encoding="utf-8").splitlines()
                except OSError:
                    continue
                for line in lines:
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict):
                        found.append(entry)
        if only_protected:
            found = [e for e in found if e.get("kind") == "withheld" or e.get("hidden")]
        return found[::-1][:limit]

    def _older(self) -> Path:
        assert self._path is not None
        return self._path.with_name(f"{self._path.stem}.1{self._path.suffix}")

    def _note(self, entry: dict[str, Any]) -> None:
        if self._path is None:
            return
        line = json.dumps({"at": time.time(), **entry}, ensure_ascii=False) + "\n"
        with self._lock:
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                if self._path.exists() and self._path.stat().st_size >= self._limit:
                    self._path.replace(self._older())
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
            except OSError:
                pass


_gate = Gate(None)


def current() -> Gate:
    return _gate


def configure(gate: Gate) -> None:
    """The gate the app uses from now on (called once, at start)."""
    global _gate
    _gate = gate
