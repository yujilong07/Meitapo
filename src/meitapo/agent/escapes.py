"""Line breaks a model wrote as the two characters `\\n`.

Qwen3 1.7B sends edit_file a new_text whose JSON holds `\\\\n` where it means a line
break: the text arrives with a backslash and an `n` in it, all on one line. Written, the
file had `def load_items(path):\\n    with open(...)` on one line, a syntax error; the
model's repair repeated the same escaping, was refused as "the same as old_text", and the
task ended stuck (py-multi-part). Its write_file of the same code had real line breaks.

A text is taken as escaped this way when it has no real line break, and a `\\n` stands
outside any string literal: inside quotes (`print("a\\nb")`) it is the language's own
escape and stays. The app does not guess past that: `unescaped` gives the text with
those breaks made real (and `\\t` after them as tabs), or None; the caller keeps the
original when the language can be checked and only the original parses.

Pure: text in, text out.
"""

from __future__ import annotations

import json

QUOTES = "\"'`"
# A `\n` right after one of these is a regular expression's (`/\n/`, `[\n]`, `(\n|x)`),
# not a line break the model escaped.
_PATTERN_BEFORE = "/[|("


def unescaped(text: str) -> str | None:
    """`text` with the line breaks it wrote as `\\n` made real, or None if it holds none."""
    if "\n" in text or "\\n" not in text:
        return None
    whole = _json_string(text)
    if whole is not None:
        return whole
    out: list[str] = []
    quote = ""
    breaks = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            pair = text[i : i + 2]
            if not quote and pair == "\\n" and (i == 0 or text[i - 1] not in _PATTERN_BEFORE):
                out.append("\n")
                breaks += 1
            elif not quote and pair == "\\t" and out and out[-1] in ("\n", "\t"):
                out.append("\t")  # indentation after a break
            else:
                out.append(pair)  # an escape of the language's own: kept as written
            i += 2
            continue
        if quote and ch == quote:
            quote = ""
        elif not quote and ch in QUOTES:
            quote = ch
        out.append(ch)
        i += 1
    return "".join(out) if breaks else None


def _json_string(text: str) -> str | None:
    """The text decoded once more when all of it is a JSON string's inside (escaped twice:
    `\\"` for its quotes too); None when it is not, or it has no line break then."""
    if '\\"' not in text and "\\\\" not in text:
        return None
    try:
        decoded = json.loads(f'"{text}"')
    except ValueError:
        return None
    return decoded if isinstance(decoded, str) and "\n" in decoded else None
