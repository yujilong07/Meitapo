"""Command-line entry point."""

from __future__ import annotations

import argparse
import sys

from meitapo.cli import models_cmd, plan_cmd
from meitapo.cli.common import CliError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="meitapo", description="Local-first agent harness for local LLMs.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    plan_cmd.register(commands)
    models_cmd.register(commands)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
