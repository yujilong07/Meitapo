"""What is wrong with a written file, read from the files alone (agent/codecheck.py)."""

from __future__ import annotations

from pathlib import Path

from meitapo.agent.codecheck import importers, problems, report, same_code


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


def test_a_change_names_the_files_that_import_what_it_removed(tmp_path: Path):
    """DeskFlow: rules.py's validate_slot became is_within_opening_hours; booking.py still
    imported the old name, broke, and was rewritten in turn."""
    root = project(tmp_path)
    (root / ".git").mkdir()
    rules = root / "app" / "domain" / "rules.py"
    before = rules.read_text()
    (root / "app" / "domain" / "booking.py").write_text("from app.domain.rules import price, Slot\n")
    (root / "app" / "api.py").write_text("import os\nfrom .domain.rules import OPEN\nfrom .domain import rules\n")
    (root / "app" / "other.py").write_text("from app.domain.booking import price\n")  # another module's name
    after = "OPEN = 8\n\ndef cost(minutes):\n    return minutes // 30\n"
    rules.write_text(after)
    assert importers(rules, before, after, tmp_path) == ["app/domain/booking.py line 1: price, Slot"]
    said = report(rules, after, tmp_path, "~/desk/app/domain/rules.py", before=before)
    assert "other files of the project import from ~/desk/app/domain/rules.py; they fail now" in said
    assert "- app/domain/booking.py line 1: price, Slot" in said and "Keep those names" in said


def test_a_change_that_removes_nothing_used_says_nothing(tmp_path: Path):
    root = project(tmp_path)
    (root / ".git").mkdir()
    rules = root / "app" / "domain" / "rules.py"
    before = rules.read_text()
    (root / "app" / "domain" / "booking.py").write_text("from app.domain.rules import price\n")
    kept = before + "\ndef extra():\n    return 1\n"
    assert importers(rules, before, kept, tmp_path) == []  # only added
    assert importers(rules, before, "def price(:", tmp_path) == []  # does not parse: the syntax error is said
    assert importers(rules, before, "OPEN = 8\n", tmp_path) == ["app/domain/booking.py line 1: price"]
    (root / ".git").rmdir()
    assert importers(rules, before, "OPEN = 8\n", tmp_path) == []  # not in a project folder: nothing is searched
    assert importers(rules, before, "OPEN = 8\n", tmp_path, project=root) != []  # a project's chat: its folder


def test_a_syntax_error_shows_the_lines_around_it(tmp_path: Path):
    """Told only "line 5: '[' was never closed", Qwen3 1.7B sent the same edit three
    times; the lines show the missing bracket and the copy its edit left."""
    from meitapo.agent.codecheck import problems

    code = (
        "import csv\n\ndef load_items(path):\n    with open(path) as handle:\n"
        "        return [Item(r) for r in csv.DictReader(handle)\n"
        "    with open(path) as handle:\n        return [Item(r) for r in csv.DictReader(handle)]\n"
    )
    found = problems(tmp_path / "core.py", code, tmp_path)[0].splitlines()
    assert found[0] == "line 5: syntax error: '[' was never closed"
    assert found[1:] == [
        "    2 | ",
        "    3 | def load_items(path):",
        "    4 |     with open(path) as handle:",
        "  > 5 |         return [Item(r) for r in csv.DictReader(handle)",
        "    6 |     with open(path) as handle:",
        "    7 |         return [Item(r) for r in csv.DictReader(handle)]",
    ]


PY = "def f(x):\n    # make sure it is local\n    if x:\n        return 1  # one\n    return 2\n"


def test_a_change_of_comments_only_is_the_same_code():
    assert same_code(Path("a.py"), PY, PY.replace("    # make sure it is local\n", ""))
    assert same_code(Path("a.py"), PY, PY.replace("# one", "# uno") + "\n\n")
    assert same_code(Path("a.js"), "// a\nlet x = 1;\n", "/* b */\nlet x = 1;\n")
    assert same_code(Path("a.c"), "/* a\n * b\n */\nint x;\n", "/* a\n * c\n */\nint x;\n")


def test_a_change_of_code_or_an_unknown_kind_is_not():
    assert not same_code(Path("a.py"), PY, PY.replace("return 2", "return 3"))
    assert not same_code(Path("a.py"), PY, PY.replace("    if x:", "if x:"))  # indentation is code
    assert not same_code(Path("a.py"), PY, PY.replace('"', "") + "def (")  # does not parse: unsure
    assert not same_code(Path("a.c"), "#include <a.h>\nint x;\n", "#include <b.h>\nint x;\n")
    assert not same_code(Path("a.txt"), "a\n", "b\n")
    assert not same_code(Path("a.py"), PY, PY)  # no change at all is said elsewhere
    assert not same_code(Path("a.c"), "int x;\n*p = 5;\n", "int x;\n*p = 6;\n")  # `*` outside a block is code


def test_a_comment_tools_read_is_code():
    assert not same_code(Path("a.py"), "x = 1  # type: ignore\n", "x = 1\n")
    assert not same_code(Path("a.py"), "x = 1\n", "x = 1  # noqa: E501\n")
    assert not same_code(Path("a.go"), "//go:embed a.txt\nvar x\n", "//go:embed b.txt\nvar x\n")
    assert not same_code(Path("a.ts"), "// @ts-ignore\nf();\n", "f();\n")
