"""`meitapo engine ...` and `meitapo serve`."""

from __future__ import annotations

import argparse
import signal
import subprocess

import httpx

from meitapo.cli.common import CliError, Progress, full_catalog, http_client, load_profile, make_plan
from meitapo.cli.format import format_assignment
from meitapo.cli.plan_cmd import add_speed_argument
from meitapo.download import DownloadError
from meitapo.engines.llamacpp import EngineError, Variant, choose_variant, install, installed_engine
from meitapo.engines.server import DEFAULT_HOST, LlamaServer, free_port, port_is_free, server_command
from meitapo.models.store import InstalledModel, ModelStore
from meitapo.paths import data_dir
from meitapo.planner import Assignment, NoFeasiblePlan, Preferences, SpeedPreference, assign

DEFAULT_PORT = 8080


def register(commands: argparse._SubParsersAction) -> None:
    engine = commands.add_parser("engine", help="install and inspect llama.cpp")
    sub = engine.add_subparsers(dest="engine_command", required=True, metavar="ACTION")
    inst = sub.add_parser("install", help="download the newest llama.cpp build for this machine")
    inst.add_argument(
        "--variant",
        choices=[v.value for v in Variant if v is not Variant.SYSTEM],
        help="backend build (default: chosen from the detected hardware)",
    )
    inst.set_defaults(handler=run_install)
    sub.add_parser("status", help="which llama.cpp is installed").set_defaults(handler=run_status)

    serve = commands.add_parser("serve", help="run a model with llama.cpp (chat UI + OpenAI-compatible API)")
    serve.add_argument("--model", help="an installed model id (default: the plan's model for --role)")
    serve.add_argument("--quant", help="which installed quant of --model")
    serve.add_argument("--role", choices=["main", "guard", "reviewer"], default="main")
    serve.add_argument("--host", default=DEFAULT_HOST)
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--no-webui", action="store_true", help="API only, no built-in chat page")
    add_speed_argument(serve)
    serve.set_defaults(handler=run_serve)


def run_install(args: argparse.Namespace) -> int:
    profile = load_profile(None)
    variant = Variant(args.variant) if args.variant else choose_variant(profile)
    print(f"Installing llama.cpp ({variant} build for {profile.os}/{profile.cpu.arch})")
    try:
        with http_client() as client:
            engine = install(client, profile, variant, progress=Progress("llama.cpp"))
    except (EngineError, DownloadError, httpx.HTTPError) as exc:
        raise CliError(str(exc)) from exc
    print(f"  {engine.tag} installed: {engine.server}")
    return 0


def run_status(args: argparse.Namespace) -> int:
    engine = installed_engine()
    if engine is None:
        print("llama.cpp is not installed. Run: meitapo engine install")
        return 1
    print(f"llama.cpp {engine.tag} ({engine.variant}): {engine.server}")
    try:
        out = subprocess.run([str(engine.server), "--version"], capture_output=True, text=True, timeout=30)
        version = (out.stdout + out.stderr).strip().splitlines()
        print("  " + (version[-2] if len(version) >= 2 else "\n  ".join(version)))
    except (OSError, subprocess.SubprocessError) as exc:
        raise CliError(f"llama-server does not run: {exc}") from exc
    return 0


def _target(args: argparse.Namespace) -> tuple[InstalledModel, Assignment]:
    store = ModelStore()
    catalog = full_catalog(store)
    profile = load_profile(None)
    if args.model:
        matches = [m for m in store.list() if m.id == args.model and (args.quant is None or m.quant == args.quant.upper())]
        if not matches:
            raise CliError(f"{args.model} is not installed (see: meitapo models list)")
        if len(matches) > 1:
            raise CliError(f"{args.model} is installed in several quants, pick one with --quant: {[m.quant for m in matches]}")
        model = matches[0]
        try:
            prefs = Preferences(speed=SpeedPreference(args.speed))
            return model, assign(profile, catalog, model.id, model.quant, prefs)
        except NoFeasiblePlan as exc:
            raise CliError(str(exc)) from exc

    result = make_plan(profile, catalog, args.speed)
    chosen = {"main": result.main, "guard": result.guard, "reviewer": result.reviewer}[args.role]
    if chosen is None:
        raise CliError(f"the plan has no separate {args.role} model; serve --role main instead")
    model = store.find(chosen.model_id, chosen.quant)
    if model is None:
        raise CliError(
            f"{chosen.model_id} {chosen.quant} is not downloaded. "
            f"Run: meitapo models pull {chosen.model_id} --quant {chosen.quant}"
        )
    return model, chosen


def _raise_keyboard_interrupt(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


def run_serve(args: argparse.Namespace) -> int:
    engine = installed_engine()
    if engine is None:
        raise CliError("llama.cpp is not installed. Run: meitapo engine install")
    model, assignment = _target(args)
    port = args.port if port_is_free(args.port, args.host) else free_port(args.host)
    profile = load_profile(None)
    command = server_command(
        engine.server, model.path, assignment,
        threads=profile.cpu.physical_cores, host=args.host, port=port, webui=not args.no_webui,
    )  # fmt: skip
    log = data_dir() / "logs" / f"llama-server-{assignment.model_id}.log"
    server = LlamaServer(command, host=args.host, port=port, log_path=log)

    # Treat `kill` / closing the terminal like Ctrl-C, so `finally` stops the server.
    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)
    print(f"Starting {format_assignment(assignment)}")
    print(f"  log: {log}")
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("  ! listening beyond this computer, with no password: anyone on the network can use it")
    try:
        server.start()
        print(f"Ready: {server.base_url}  (chat page in the browser; OpenAI-compatible API at {server.base_url}/v1)")
        print("Press Ctrl-C to stop.")
        code = server.wait()
        raise CliError(f"llama-server stopped by itself (code {code}):\n{server.log_tail()}")
    except EngineError as exc:
        raise CliError(str(exc)) from exc
    except KeyboardInterrupt:
        print("\nStopping...")
        return 0
    finally:
        server.stop()
