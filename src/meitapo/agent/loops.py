"""Whether a growing text has started going round: the chat's streamed answers, and the
long files the guided path writes (agent/structured.py), and a commit's explanation."""

from __future__ import annotations

import re

SENTENCE_END = re.compile(r"(?<=[.!?…])\s+|\n+")
# A sentence this long, word for word twice, is copied, not said again by chance
# (Qwen3 1.7B ended three answers in a row with the same 115-character sentence).
COPIED_SENTENCE = 60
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


def looping(text: str) -> int | None:
    """Where an answer starts saying the same again: its newest finished sentences
    (`newest_sentences`) were already said in it; None if they were not. Checked as each
    sentence ends, so a loop is cut on its first repeat."""
    newest = newest_sentences(text)
    if newest is None:
        return None
    start, window = newest
    return start if text.find(window) < start else None


def newest_sentences(text: str) -> tuple[int, str] | None:
    """The newest finished sentences of a growing text, as few as make COPIED_SENTENCE
    characters (short sentences loop too), and where they start; None if not enough
    is finished yet. The last piece is left out: it may still be growing."""
    ends = [m.start() for m in SENTENCE_END.finditer(text)]
    if not ends:
        return None
    end = ends[-1]
    for start in [0, *[m.end() for m in SENTENCE_END.finditer(text)]][len(ends) - 1 :: -1]:
        window = text[start:end].strip()
        if len(window) >= COPIED_SENTENCE:
            return start + (len(text[start:end]) - len(text[start:end].lstrip())), window
    return None
