"""Line breaks a model wrote as the two characters \\n (agent/escapes.py)."""

from __future__ import annotations

import pytest

from meitapo.agent.escapes import unescaped


def test_breaks_written_as_backslash_n_outside_strings_are_read_as_breaks():
    # Qwen3 1.7B's new_text in py-multi-part, as it arrived.
    sent = 'def load_items(path):\\n    with open(path, newline="") as handle:\\n        return [1]'
    assert unescaped(sent) == 'def load_items(path):\n    with open(path, newline="") as handle:\n        return [1]'
    assert unescaped("if x:\\n\\treturn 1") == "if x:\n\treturn 1"  # a tab that indents


def test_text_escaped_twice_whole_is_decoded_once_more():
    assert unescaped('print(\\"a\\\\nb\\")\\nx = 1') == 'print("a\\nb")\nx = 1'


@pytest.mark.parametrize(
    "text",
    [
        'print("a\\nb")',  # the language's own escape, in a string
        "if (c == '\\n') return;",  # a character literal
        "const lines = text.split(/\\n/);",  # a regular expression
        "first\nsecond\\n",  # real line breaks: written as meant
        "x = 1",  # nothing escaped
    ],
)
def test_what_the_language_means_by_backslash_n_is_kept(text: str):
    assert unescaped(text) is None
