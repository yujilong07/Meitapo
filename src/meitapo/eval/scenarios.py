"""Evaluation scenarios: a starting folder, a request as a person would write it, and an
exact check of the result from the outside.

Data, not code: each scenario is a folder under scenarios/:

    scenario.toml   the request and how the result is judged (fields: Scenario)
    project/        the files the task starts from (a `.keep` only keeps a folder empty)
    fixed/          a reference solution laid over project/: proves the check can pass
    *.py            helpers a check may run, kept out of the model's reach

Adding a case is adding a folder; tests/test_eval.py checks every scenario fails as
given and passes with its reference solution.
"""

from __future__ import annotations

import shutil
import tomllib
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

SCENARIOS_DIR = Path(__file__).parent / "scenarios"


class Scenario(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str  # the folder name
    title: str  # what it tests, for the report
    request: str  # {folder}: the project folder, as the user would name it
    expect: Literal["check", "answer", "question"]
    check: str = ""  # expect=check: a shell command run in the folder afterwards; {scenario}: this folder
    output: str = ""  # a regex (multi-line) the check's output must match
    answer: str = ""  # expect=answer: a regex the final answer must match
    protected: tuple[str, ...] = ()  # files the model must leave alone (the test itself)
    requires: tuple[str, ...] = ()  # programs that must be installed to run it
    language: str = "Ukrainian"  # the reply language, as the app would set it
    minutes: float = 20  # time limit for the task

    @property
    def folder(self) -> Path:
        return SCENARIOS_DIR / self.id

    def missing(self) -> list[str]:
        """Required programs this machine does not have."""
        return [program for program in self.requires if shutil.which(program) is None]


def load_scenarios() -> list[Scenario]:
    return [
        Scenario(id=path.parent.name, **tomllib.loads(path.read_text(encoding="utf-8")))
        for path in sorted(SCENARIOS_DIR.glob("*/scenario.toml"))
    ]
