"""Every code the core sends for the interface to explain has its text in both languages.

The interface shows a note by its code (`message.push.<reason>`); a code with no text
shows as the raw key ("message.push.goes_on" reached the owner that way)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from meitapo.app import chat

I18N = Path(__file__).parents[1] / "frontend" / "src" / "lib" / "i18n.ts"


def _tables() -> dict[str, set[str]]:
    """The keys of each language's table (`const uk = {...}`, `const en: ... = {...}`)."""
    text = I18N.read_text()
    tables = {}
    for language in ("uk", "en"):
        body = text[text.index(f"const {language}"):]
        body = body[: body.index("\n};")]
        tables[language] = set(re.findall(r'^\s+"([a-z0-9_.]+)":', body, re.M))
    return tables


@pytest.mark.parametrize(
    ("prefix", "codes"),
    [
        ("message.push", chat.PUSHES),
        ("message.stuck", chat.STUCK_REASONS),
        ("message.handoff", chat.HANDOFF_REASONS),
    ],
)
def test_every_note_the_core_sends_has_its_text(prefix: str, codes: dict):
    for language, keys in _tables().items():
        assert len(keys) > 100  # the table was found
        missing = sorted(code for code in codes if f"{prefix}.{code}" not in keys)
        assert missing == [], f"{language}: {prefix} has no text for {missing}"
