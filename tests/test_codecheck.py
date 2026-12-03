"""What is wrong with a written file, read from the files alone (agent/codecheck.py)."""

from __future__ import annotations

from pathlib import Path

from meitapo.agent.codecheck import problems


def project(tmp_path: Path) -> Path:
    root = tmp_path / "desk"
    (root / "app" / "domain").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text("")
    (root / "app" / "domain" / "__init__.py").write_text("")
    (root / "app" / "domain" / "rules.py").write_text(
        "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    from datetime import date\n"
        "OPEN = 8\n\ndef price(minutes):\n    return minutes // 30\n\nclass Slot:\n    pass\n"
    )
    return root


def test_the_defects_of_a_layer_that_cannot_run(tmp_path: Path):
    """DeskFlow's routers and services, as Gemma 4 12B wrote them."""
    root = project(tmp_path)
    service = root / "app" / "domain" / "booking.py"
    code = (
        "from fastapi import HTTPException\n"  # not the project's: never judged
        "from app.domain.rules import price, Slot, check_slot_availability\n"
        "from app.db.session import get_db\n"
        "from .rules import OPEN, date\n"
        "import app.domain.missing\n"
        "def accept(entry):\n    pass\n"
        "def stats():\n    \"\"\"Totals.\"\"\"\n    raise NotImplementedError\n"
        "def cancel(b):\n    b.status = 'CANCELLED'\n    pass\n"
    )
    assert problems(service, code, root) == [
        "line 6: accept() does nothing (its body is `pass`)",
        "line 8: stats() is not written (it raises NotImplementedError)",
        "line 13: cancel() ends in `pass` where its work should be",
        "line 2: rules.py has no check_slot_availability (imported from app.domain.rules)",
        "line 3: imports app.db.session, which is not in the project (no such file)",
        "line 5: imports app.domain.missing, which is not in the project (no such file)",
    ]


def test_what_is_not_a_problem(tmp_path: Path):
    root = project(tmp_path)
    path = root / "app" / "domain" / "ok.py"
    code = (
        "import os\nfrom abc import ABC, abstractmethod\nfrom app.domain import rules\n"
        "from app.domain.rules import price\n\nclass Port(ABC):\n    @abstractmethod\n    def get(self):\n        pass\n"
        "    def doc(self):\n        \"\"\"A protocol's method.\"\"\"\n"
        "try:\n    x = price(30)\nexcept ValueError:\n    pass\n"
    )
    assert problems(path, code, root) == []
    assert problems(root / "notes.md", "def x(:", root) == []  # not Python
    assert problems(path, "def f(:\n", root)[0].startswith("line 1: syntax error")
    assert problems(path, "   \n", root) == ["the file is empty"]
