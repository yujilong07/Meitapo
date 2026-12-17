"""`meitapo` / `meitapo app`: the desktop app; `meitapo shortcut`: add it to the app menu."""

from __future__ import annotations

import argparse

from meitapo.cli.common import CliError


def register(commands: argparse._SubParsersAction) -> None:
    app = commands.add_parser("app", help="open the Meitapo window (the default when no command is given)")
    app.add_argument("--no-window", action="store_true", help="run the core only and print its address")
    app.add_argument("--port", type=int, help="port for the local API (default: a free one)")
    app.add_argument("--debug", action="store_true", help="enable the web inspector in the window")
    app.set_defaults(handler=run_app)

    shortcut = commands.add_parser("shortcut", help="add Meitapo to the desktop application menu")
    shortcut.set_defaults(handler=run_shortcut)


def run_app(args: argparse.Namespace) -> int:
    from meitapo.app.desktop import AppError, run  # heavy imports only when the app runs

    try:
        return run(
            window=not getattr(args, "no_window", False),
            port=getattr(args, "port", None),
            debug=getattr(args, "debug", False),
        )
    except AppError as exc:
        raise CliError(str(exc)) from exc


def run_shortcut(args: argparse.Namespace) -> int:
    from meitapo.app.desktop import AppError, install_shortcut

    try:
        entry = install_shortcut()
    except AppError as exc:
        raise CliError(str(exc)) from exc
    print(f"Added to the application menu: {entry}")
    return 0
