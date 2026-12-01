"""Shared helpers for CLI commands."""

from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx

from meitapo import __version__
from meitapo.calibration import Calibration, CalibrationStore
from meitapo.catalog import Catalog
from meitapo.hardware import HardwareProfile, detect
from meitapo.models.store import ModelStore, with_installed
from meitapo.planner import NoFeasiblePlan, Preferences, RuntimePlan, SpeedPreference, plan


class CliError(Exception):
    """An expected failure: printed as a one-line error, no traceback."""


def load_profile(path: Path | None) -> HardwareProfile:
    if path is None:
        return detect()
    return HardwareProfile.model_validate_json(path.read_text())


def full_catalog(store: ModelStore) -> Catalog:
    return with_installed(Catalog.load_default(), store.list())


def calibration_for(profile: HardwareProfile) -> Calibration | None:
    """Measurements from `meitapo bench` on this hardware, if any (none for other machines' profiles)."""
    return CalibrationStore().load(profile)


def make_plan(profile: HardwareProfile, catalog: Catalog, speed: str) -> RuntimePlan:
    try:
        return plan(profile, catalog, Preferences(speed=SpeedPreference(speed)), calibration_for(profile))
    except NoFeasiblePlan as exc:
        raise CliError(f"no plan: {exc}") from exc


def http_client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(30.0, read=120.0),
        headers={"User-Agent": f"meitapo/{__version__}"},
    )


class Progress:
    """Single-line download progress on stderr."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.started = time.monotonic()
        self.last = 0.0

    def __call__(self, done: int, total: int) -> None:
        now = time.monotonic()
        if now - self.last < 0.2 and done < total:
            return
        self.last = now
        speed = done / max(now - self.started, 1e-6) / 1e6
        pct = f"{100 * done / total:5.1f}%" if total else ""
        sys.stderr.write(f"\r  {self.label}: {done / 1e9:.2f}/{total / 1e9:.2f} GB {pct} {speed:6.1f} MB/s ")
        sys.stderr.flush()
        if done >= total:
            sys.stderr.write("\n")
