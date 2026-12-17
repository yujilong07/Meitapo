"""Writes docs/decisions-index.md: one line for each entry of docs/decisions.md, so a reader (or a model) finds a decision
without reading the 200 KB file, then reads that one entry by its number.

    .venv/bin/python tools/decisions_index.py          # writes the index
    .venv/bin/python tools/decisions_index.py --check   # exit 1 when the index is not what the entries say
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DECISIONS = ROOT / "docs" / "decisions.md"
INDEX = ROOT / "docs" / "decisions-index.md"
HEADER = """# Decisions: index

One line for each entry of [decisions.md](decisions.md). Read the entry you need, not the file: for number 45,
`sed -n '/^## 45\\./,/^## 46\\./p' docs/decisions.md`. A later entry can replace part of an earlier one; it says which.
This file is written by `tools/decisions_index.py`; a test fails when it is out of date.

"""


def entries(text: str) -> list[str]:
    return [line[3:].strip() for line in text.splitlines() if re.match(r"^## \d+\. ", line)]


def render(text: str) -> str:
    return HEADER + "\n".join(f"- {title}" for title in entries(text)) + "\n"


if __name__ == "__main__":
    source = DECISIONS.read_text(encoding="utf-8")
    wanted = render(source)
    if "--check" in sys.argv:
        sys.exit(0 if INDEX.exists() and INDEX.read_text(encoding="utf-8") == wanted else 1)
    INDEX.write_text(wanted, encoding="utf-8")
    print(f"{len(entries(source))} entries in {INDEX.relative_to(ROOT)}")
