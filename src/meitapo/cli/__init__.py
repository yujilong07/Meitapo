"""Command-line entry point."""

from __future__ import annotations

import argparse
import sys

import httpx

from meitapo.cli import app_cmd, engine_cmd, eval_cmd, models_cmd, plan_cmd
from meitapo.cli.common import CliError


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="meitapo", description="Local-first agent harness for local LLMs.")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    app_cmd.register(commands)
    plan_cmd.register(commands)
    models_cmd.register(commands)
    engine_cmd.register(commands)
    eval_cmd.register(commands)

    args = parser.parse_args(argv)
    # Print each line as it happens even when piped to a log or another program.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)
    try:
        handler = getattr(args, "handler", app_cmd.run_app)  # no command: open the app
        return handler(args)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except httpx.TransportError as exc:
        print(
            f"error: network problem ({exc}). Are you offline? "
            "Planning and installed models work without a network.",
            file=sys.stderr,
        )
        return 1
    except httpx.HTTPStatusError as exc:
        print(f"error: {exc.request.url.host} answered HTTP {exc.response.status_code}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
