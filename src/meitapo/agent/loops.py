"""Whether a growing text has started going round: the chat's streamed answers, and the
long files the guided path writes (agent/structured.py)."""

from __future__ import annotations

# A text going round with no sentence end: its last LOOP_WINDOW characters found
# LOOP_TIMES times in it.
LOOP_WINDOW = 240
LOOP_TIMES = 3


def repeating(text: str, whole: bool = False) -> int | None:
    """Where a growing text started going round, judged by its characters, not sentences:
    its last LOOP_WINDOW characters are in it LOOP_TIMES times. Qwen3 1.7B wrote "то якщо
    він існує, то якщо він не існує, …" with no sentence end, which the chat's sentence
    check waits for: 59,000 characters, 20 minutes on one step, until the context ended.
    The text is kept up
    to the end of the window's first appearance. None if it is not going round.

    `whole`: only when what lies between the repeats repeats too, unit after unit, at the
    end. For code: tests build the same objects in each test (Qwen3.5 9B's test file for
    deskflow-mini was cut three times as a loop, at 1,356 characters once)."""
    if len(text) < LOOP_WINDOW * LOOP_TIMES:
        return None
    window = text[-LOOP_WINDOW:]
    if text.count(window) < LOOP_TIMES:
        return None
    if whole:
        before = text.rfind(window, 0, len(text) - 1)  # the repeat before the last one
        unit = text[before + LOOP_WINDOW - len(text) :] if before >= 0 else ""
        if not unit or not text.endswith(unit * LOOP_TIMES):
            return None
    return text.find(window) + LOOP_WINDOW
