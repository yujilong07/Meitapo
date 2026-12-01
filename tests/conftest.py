from __future__ import annotations

from pathlib import Path

import pytest

from meitapo.catalog import Catalog
from meitapo.hardware import HardwareProfile

PROFILES_DIR = Path(__file__).parent / "fixtures" / "profiles"
ALL_PROFILES = sorted(p.stem for p in PROFILES_DIR.glob("*.json"))
# Profiles on which at least one model must fit.
RUNNABLE_PROFILES = [name for name in ALL_PROFILES if name != "sbc_arm_2gb"]


def load_profile(name: str) -> HardwareProfile:
    return HardwareProfile.model_validate_json((PROFILES_DIR / f"{name}.json").read_text())


@pytest.fixture(scope="session")
def catalog() -> Catalog:
    return Catalog.load_default()
