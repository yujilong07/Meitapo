from __future__ import annotations

import os
from pathlib import Path

import pytest

from meitapo.agent import sandbox, structured
from meitapo.catalog import Catalog
from meitapo.hardware import HardwareProfile
from meitapo.hardware.types import Note

PROFILES_DIR = Path(__file__).parent / "fixtures" / "profiles"
ALL_PROFILES = sorted(p.stem for p in PROFILES_DIR.glob("*.json"))
# Profiles on which at least one model must fit.
RUNNABLE_PROFILES = [name for name in ALL_PROFILES if name != "sbc_arm_2gb"]


def load_profile(name: str) -> HardwareProfile:
    return HardwareProfile.model_validate_json((PROFILES_DIR / f"{name}.json").read_text())


@pytest.fixture(scope="session")
def catalog() -> Catalog:
    return Catalog.load_default()


@pytest.fixture(autouse=True)
def _no_sandbox_unless_asked(monkeypatch: pytest.MonkeyPatch):
    """Commands run without bubblewrap in tests, so the suite does not depend on the host
    (tests/test_sandbox.py probes the real one). MEITAPO_TESTS_SANDBOXED=1 runs the whole
    suite inside the sandbox where it works."""
    if os.environ.get("MEITAPO_TESTS_SANDBOXED") == "1":
        return
    missing = sandbox.Probe(None, Note(code="sandbox.missing", message="tests run without a sandbox"))
    monkeypatch.setattr(sandbox, "probe", lambda *args, **kwargs: missing)


@pytest.fixture(autouse=True)
def _fresh_model_room():
    """What one test's model taught about reasoning room must not leak into the next."""
    structured.forget()
    yield
    structured.forget()

