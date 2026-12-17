"""`meitapo hw` and `meitapo plan`."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from meitapo.cli.common import full_catalog, load_profile, make_plan
from meitapo.cli.format import format_plan, format_profile
from meitapo.models.store import ModelStore
from meitapo.planner import SpeedPreference


def register(commands: argparse._SubParsersAction) -> None:
    hw = commands.add_parser("hw", help="detect this machine's hardware")
    hw.add_argument("--json", action="store_true", help="print the profile as JSON")
    hw.set_defaults(handler=run_hw)

    pl = commands.add_parser("plan", help="choose models and settings for this (or another) machine")
    pl.add_argument("--profile", type=Path, help="use a saved hardware profile (JSON) instead of detecting")
    add_speed_argument(pl)
    pl.add_argument("--json", action="store_true", help="print the plan as JSON")
    pl.set_defaults(handler=run_plan)


def add_speed_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--speed",
        choices=[s.value for s in SpeedPreference],
        default=SpeedPreference.BALANCED.value,
        help="trade model strength for speed (default: balanced)",
    )


def run_hw(args: argparse.Namespace) -> int:
    profile = load_profile(None)
    print(profile.model_dump_json(indent=2) if args.json else format_profile(profile))
    return 0


def run_plan(args: argparse.Namespace) -> int:
    store = ModelStore()
    profile = load_profile(args.profile)
    have = frozenset() if args.profile else frozenset((m.id, m.quant) for m in store.list())
    result = make_plan(profile, full_catalog(store), args.speed, have)
    if args.json:
        print(json.dumps(result.model_dump(mode="json"), indent=2))
        return 0
    print(format_profile(profile))
    print()
    installed = None if args.profile else {(m.id, m.quant) for m in store.list()}
    print(format_plan(result, installed))
    return 0
