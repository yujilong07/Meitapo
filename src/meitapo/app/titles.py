"""A task's name: from its request (the same in the list, the chat and the task queue),
then the model's own name for it (`named`) once its first request is done."""

from __future__ import annotations

import re

# What starts a line without saying anything: a heading, a quote, a list item or a number.
_MARKER = re.compile(r"^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)")
_FENCE = re.compile(r"^(?:```|~~~)")
_ENDS = " ,;:—–-"
_QUOTES = "\"'«»“”„`*_ "
MAX_WORDS = 10  # more is a sentence about the task, not its name


def title_of(text: str, limit: int) -> str:
    """The first line that says something, without the marks of a heading, a quote or a
    list, cut where a word ends (one long word is cut anyway). Lines that open or close
    code are skipped. A request with nothing else is named by its text as it is."""
    line = ""
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or _FENCE.match(stripped):
            continue
        while (marker := _MARKER.match(stripped)) is not None:
            stripped = stripped[marker.end() :].strip()
        if stripped:
            line = stripped
            break
    line = " ".join(line.split()) or " ".join(text.split())
    if len(line) > limit:
        cut = line[: limit - 1]
        space = cut.rfind(" ")
        if space > limit // 2:
            cut = cut[:space]
        return cut.rstrip(_ENDS + ".") + "…"
    # a full stop ends a sentence, not a name; "..." and "…" stay
    if line.endswith(".") and not line.endswith(".."):
        line = line[:-1]
    return line.rstrip(_ENDS) or line


def named(text: str, limit: int) -> str | None:
    """The model's name for a task from its reply, or None when the reply is not a name:
    the first line, without quotes, marks and a full stop. Markup, or more than MAX_WORDS
    words, is something else (a sentence of the answer, a tool call)."""
    line = next((raw.strip() for raw in text.splitlines() if raw.strip()), "")
    while (marker := _MARKER.match(line)) is not None:
        line = line[marker.end() :].strip()
    line = line.strip(_QUOTES).rstrip(".!;:,").strip(_QUOTES)
    if not line or len(line.split()) > MAX_WORDS or any(c in line for c in "<>{}[]"):
        return None
    return title_of(line, limit)
