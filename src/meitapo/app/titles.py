"""A task's name: from its request (the same in the list, the chat and the task queue),
then the model's own name for it (`named`) once its first request is done."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter

# What starts a line without saying anything: a heading, a quote, a list item or a number.
_MARKER = re.compile(r"^(?:#{1,6}\s+|>\s*|[-*+]\s+|\d+[.)]\s+)")
_FENCE = re.compile(r"^(?:```|~~~)")
_ENDS = " ,;:—–-"
_QUOTES = "\"'«»“”„` "
# Bold or italic around the whole name (Markdown); `__init__` keeps its underscores.
_EMPHASIS = re.compile(r"^(\*{1,3}|_{1,3})(\S.*?)\1$")
# A label before the name, in any language ("Name: …", "Відповідь: …" from Qwen3 1.7B): one
# word of letters and a colon. A word with other signs stays ("C++: збірка").
_LABEL = re.compile(r"^[^\W\d_]+\s*[:：]\s*(?=\S)")
MAX_WORDS = 8  # NAME_ASK asks for 2 to 6; more is a sentence about the task, not its name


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


def _script(text: str) -> str | None:
    """The writing system most letters of `text` are in (LATIN, CYRILLIC, CJK, ...)."""
    scripts = Counter(unicodedata.name(c, "?").split()[0] for c in text if c.isalpha())
    return scripts.most_common(1)[0][0] if scripts else None


def named(text: str, limit: int, answer: str = "", request: str = "") -> str | None:
    """The model's name for a task from its reply, or None when the reply is not a name:
    the first line, without quotes, emphasis, a label and a full stop. Markup, more than
    MAX_WORDS words, a question, the start of its own `answer` said again (small models
    copy an earlier answer), or a name in another writing system than the `request` (Qwen3
    1.7B named a Ukrainian request in English) is something else."""
    line = next((raw.strip() for raw in text.splitlines() if raw.strip()), "")
    while (marker := _MARKER.match(line)) is not None:
        line = line[marker.end() :].strip()
    line = _LABEL.sub("", line.strip(_QUOTES)).strip(_QUOTES)
    if (emphasis := _EMPHASIS.match(line)) is not None:
        line = emphasis.group(2).strip()
    line = line.rstrip(".!;:,").strip(_QUOTES)
    if not line or len(line.split()) > MAX_WORDS or any(c in line for c in "<>{}[]") or line.endswith("?"):
        return None
    said = " ".join(answer.split()).casefold()
    if said and said.startswith(line.casefold()):
        return None
    wanted = _script(request)
    if wanted is not None and wanted not in {unicodedata.name(c, "?").split()[0] for c in line if c.isalpha()}:
        return None
    return title_of(line, limit)
