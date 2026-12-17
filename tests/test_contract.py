"""The task contract (agent/contract.py): read from the request before the work."""

from __future__ import annotations

import json

import pytest

from meitapo.agent import contract, structured, workflows


def test_a_form_becomes_a_contract_without_blanks_or_repeats():
    terms = contract.parse(json.dumps({"changes": True, "done_when": ["wc.py prints lines words chars", " ", "wc.py prints lines words chars", "  it  runs  "]}))
    assert terms.done_when == ("wc.py prints lines words chars", "it runs")
    assert contract.Contract.from_detail(terms.detail()) == terms
    assert "1. wc.py prints lines words chars" in terms.text() and "Changes to files: asked." in terms.text()


@pytest.mark.parametrize("text", ["", "[]", json.dumps({"changes": "yes", "done_when": ["x"]}), json.dumps({"changes": True, "done_when": []})])
def test_no_usable_form_is_no_contract(text: str):
    with pytest.raises(structured.StructuredError):
        contract.parse(text)


@pytest.mark.parametrize(
    ("request_", "kind"),
    [("Що поверне greet(\"Оля\")?", "answer"), ("Поясни, як працює кеш", "analyze"),
     ("Виправ помилку в stats.py", "debug"), ("Створи wc.py", "change"), ("Зроби рев'ю коду", "review")],
)  # fmt: skip
def test_the_kind_of_a_request_by_its_words(request_: str, kind: str):
    assert workflows.mode(request_) == kind


def test_a_contract_the_user_wrote_keeps_what_says_something():
    assert contract.edited(False, [" a  b ", "", "a b", "c"]) == contract.Contract(False, ("a b", "c"))
    assert contract.edited(True, ["", "  "]) is None
    assert contract.edited(True, ["x"] * 3 + [str(n) for n in range(6)]) is None  # seven conditions
    assert contract.edited(True, ["x" * 301]) is None
