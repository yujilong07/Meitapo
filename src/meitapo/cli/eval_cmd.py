"""`meitapo eval`: run real tasks with a model, unattended, and score them.

Made for a laptop that is on only in the daytime: `--minutes` bounds a sitting, a round
carries over to the next sitting, and everything runs at the lowest CPU priority so the
machine stays usable meanwhile.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import time

from meitapo.cli.common import CliError, full_catalog, launch_devices, load_profile
from meitapo.cli.engine_cmd import resolve_target, tuned_flags
from meitapo.cli.format import format_assignment
from meitapo.cli.plan_cmd import add_speed_argument
from meitapo.engines.llamacpp import EngineError, installed_engine
from meitapo.engines.server import DEFAULT_HOST, LlamaServer, free_port, server_command
from meitapo.eval.runner import Rounds, report, run_scenario
from meitapo.models.store import ModelStore
from meitapo.eval.scenarios import load_scenarios
from meitapo.paths import data_dir


def register(commands: argparse._SubParsersAction) -> None:
    run = commands.add_parser("eval", help="run real tasks with a model, unattended, and score them")
    run.add_argument("--minutes", type=float, default=30, help="start no new task after this many minutes (default: 30)")
    run.add_argument("--model", help="an installed model id (default: the plan's model)")
    run.add_argument("--quant", help="which installed quant of --model")
    run.add_argument("--role", choices=["main", "guard", "reviewer"], default="main", help=argparse.SUPPRESS)
    add_speed_argument(run)
    run.add_argument("--only", help="comma-separated scenario ids")
    run.add_argument("--new-round", action="store_true", help="start over: run every scenario again")
    run.add_argument("--report", action="store_true", help="show the current round's results and exit")
    run.add_argument("--list", action="store_true", help="list the scenarios and exit")
    run.set_defaults(handler=run_eval)


def run_eval(args: argparse.Namespace) -> int:
    scenarios = load_scenarios()
    if args.only:
        wanted = {s.strip() for s in args.only.split(",") if s.strip()}
        unknown = wanted - {s.id for s in scenarios}
        if unknown:
            raise CliError(f"no such scenario: {', '.join(sorted(unknown))} (see: meitapo eval --list)")
        scenarios = [s for s in scenarios if s.id in wanted]
    if args.list:
        for scenario in scenarios:
            missing = scenario.missing()
            print(f"  {scenario.id:<16} {scenario.title}" + (f"  [needs {', '.join(missing)}]" if missing else ""))
        return 0

    model, assignment = resolve_target(args)
    label = f"{assignment.model_id}-{model.quant}"
    rounds = Rounds(data_dir() / "eval" / label)
    if args.report:
        print(f"{label}, round {rounds.current().name}:")
        print(report(Rounds.results(rounds.current()), scenarios))
        return 0

    round_dir = rounds.current(new=args.new_round)
    done = {r.scenario for r in Rounds.results(round_dir)}
    todo = []
    for scenario in scenarios:
        missing = scenario.missing()
        if missing:
            print(f"  skipped {scenario.id}: needs {', '.join(missing)}")
        elif scenario.id not in done:
            todo.append(scenario)
    if not todo:
        print(report(Rounds.results(round_dir), scenarios))
        print("\nThis round is complete. Start another with: meitapo eval --new-round")
        return 0

    engine = installed_engine()
    if engine is None:
        raise CliError("llama.cpp is not installed. Run: meitapo engine install")
    if hasattr(os, "nice"):
        os.nice(19)  # the lowest priority, inherited by the model server: the laptop stays usable
    port = free_port()
    profile = load_profile(None)
    command = server_command(
        engine.server, model.path, assignment, threads=profile.cpu.physical_cores, port=port, webui=False,
        flags=tuned_flags(profile, assignment), sampling=full_catalog(ModelStore()).get(model.id).sampling,
        device=launch_devices(profile, assignment),
    )  # fmt: skip
    server = LlamaServer(command, host=DEFAULT_HOST, port=port, log_path=data_dir() / "logs" / f"eval-{label}.log")
    signal.signal(signal.SIGTERM, _interrupt)
    print(f"Evaluating {format_assignment(assignment)}")
    print(f"  round {round_dir.name}: {len(done)} done, {len(todo)} to go; new tasks start for {args.minutes:g} min")
    print("  Each task runs in its own copy under ~/.cache/meitapo-eval; your files are not touched.")
    deadline = time.monotonic() + args.minutes * 60
    try:
        server.start()
        for index, scenario in enumerate(todo, 1):
            if time.monotonic() > deadline:
                print(f"\nTime is up; {len(todo) - index + 1} left for the next run (same command).")
                break
            print(f"\n[{index}/{len(todo)}] {scenario.id}: {scenario.title}", flush=True)
            result = asyncio.run(run_scenario(scenario, server.base_url, chats=round_dir / "chats", model=label))
            Rounds.add(round_dir, result)
            print(f"  {'✓' if result.passed else '✗'} {result.verdict} ({result.minutes:g} min)")
            print(f"    {result.signals.summary()}")
    except EngineError as exc:
        raise CliError(str(exc)) from exc
    except KeyboardInterrupt:
        print("\nStopped; finished tasks are kept, the rest runs next time.")
    finally:
        server.stop()
    print(f"\n{label}, round {round_dir.name}:")
    print(report(Rounds.results(round_dir), load_scenarios()))
    return 0


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt
