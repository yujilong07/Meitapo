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
from collections.abc import Callable
from pathlib import Path

from meitapo.cli.common import CliError, full_catalog, launch_devices, load_profile
from meitapo.cli.engine_cmd import resolve_target, tuned_flags
from meitapo.cli.format import format_assignment
from meitapo.cli.plan_cmd import add_speed_argument
from meitapo.engines.llamacpp import EngineError, installed_engine
from meitapo.app.reviewer import Reviewer
from meitapo.calibration import CalibrationStore
from meitapo.engines.server import DEFAULT_HOST, LlamaServer, free_port, restore_slot, save_slot, server_command
from meitapo.engines.sleep import lost_in_sleep
from meitapo.eval.runner import Rounds, report, run_scenario
from meitapo.hardware import HardwareProfile
from meitapo.models.store import ModelStore
from meitapo.planner import Assignment, Preferences, ReviewerChoice, SpeedPreference, choose_reviewer
from meitapo.eval.scenarios import load_scenarios
from meitapo.paths import data_dir


def register(commands: argparse._SubParsersAction) -> None:
    run = commands.add_parser("eval", help="run real tasks with a model, unattended, and score them")
    run.add_argument("--minutes", type=float, default=30, help="start no new task after this many minutes (default: 30)")
    run.add_argument("--model", help="an installed model id (default: the plan's model)")
    run.add_argument("--quant", help="which installed quant of --model")
    run.add_argument("--role", choices=["main", "guard", "reviewer"], default="main", help=argparse.SUPPRESS)
    run.add_argument(
        "--reviewer", default="auto",
        help="who reviews the work: auto (a stronger installed model, as the app picks it), none (the model "
        "itself), or an installed model id (default: auto)",
    )  # fmt: skip
    add_speed_argument(run)
    run.add_argument(
        "--context", type=int,
        help="the longest context the work gets, taken when it costs little speed (default: the plan's), "
        "with --model; its rounds are kept apart",
    )  # fmt: skip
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

    if args.context and not args.model:
        raise CliError("--context needs --model")
    model, assignment = resolve_target(args)
    profile = load_profile(None)
    store = ModelStore()
    choice = _reviewer_choice(args.reviewer, profile, store, assignment, SpeedPreference(args.speed))
    label = f"{assignment.model_id}-{model.quant}" + (f"-ctx{args.context}" if args.context else "")
    if choice is not None:  # another pipeline: its own rounds
        label += f"+{choice.assignment.model_id}-{choice.assignment.quant}"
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
    slots = data_dir() / "cache" / "slots"
    slots.mkdir(parents=True, exist_ok=True)  # llama-server refuses a missing one
    command = server_command(
        engine.server, model.path, assignment, threads=profile.cpu.physical_cores, port=port, webui=False,
        flags=tuned_flags(profile, assignment), sampling=full_catalog(store).get(model.id).sampling,
        device=launch_devices(profile, assignment), slot_dir=slots,
    )  # fmt: skip
    server = LlamaServer(command, host=DEFAULT_HOST, port=port, log_path=data_dir() / "logs" / f"eval-{label}.log")
    reviewer = None
    if choice is not None:
        reviewer = Reviewer(choice, lambda c: _helper_server(c, profile, store, engine.server), _EvalMain(server, slots))
    signal.signal(signal.SIGTERM, _interrupt)
    print(f"Evaluating {format_assignment(assignment)}")
    if choice is not None:
        how = "beside it" if choice.alongside else "in its place for each review"
        print(f"  reviewed by {format_assignment(choice.assignment)}, {how}")
    print(f"  round {round_dir.name}: {len(done)} done, {len(todo)} to go; new tasks start for {args.minutes:g} min")
    print("  Each task runs in its own copy under ~/.cache/meitapo-eval; your files are not touched.")
    deadline = time.monotonic() + args.minutes * 60
    restart = _restart_after_sleep(server, assignment, choice)
    try:
        server.start()
        for index, scenario in enumerate(todo, 1):
            if time.monotonic() > deadline:
                print(f"\nTime is up; {len(todo) - index + 1} left for the next run (same command).")
                break
            print(f"\n[{index}/{len(todo)}] {scenario.id}: {scenario.title}", flush=True)
            result = asyncio.run(run_scenario(
                scenario, server.base_url, chats=round_dir / "chats", model=label,
                reviewer=reviewer.session if reviewer is not None else None,
                restart=restart,
            ))  # fmt: skip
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


def _restart_after_sleep(
    server: LlamaServer, main: Assignment, reviewer: ReviewerChoice | None
) -> Callable[[float], None] | None:
    """After a sleep a model on a GPU may hang (decision 70), the main model or its
    reviewer: what starts the main model again then. None when both survive sleep."""
    on_gpu = lost_in_sleep(main)
    if not on_gpu and (reviewer is None or not lost_in_sleep(reviewer.assignment)):
        return None
    return lambda woke: _wake(server, on_gpu, woke)


def _wake(server: LlamaServer, on_gpu: bool, woke: float) -> None:
    """After the computer slept (seen at `woke`, time.monotonic()), once the task it cut
    short has ended: a main model server that died in the sleep starts again, and one on
    a GPU is started again, unless a review's end started it after the sleep."""
    if not server.running:
        server.start()
    elif on_gpu and server.started_at < woke:
        server.restart()


def _interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


EVAL_SLOT = "eval-main.bin"  # not the app's (both may run reviews at once)


def _reviewer_choice(
    wanted: str, profile: HardwareProfile, store: ModelStore, main: Assignment, speed: SpeedPreference
) -> ReviewerChoice | None:
    if wanted == "none":
        return None
    catalog = full_catalog(store)
    installed = {(m.id, m.quant) for m in store.list()}
    if wanted != "auto":
        model_id, _, quant = wanted.partition(":")
        installed = {(i, q) for i, q in installed if i == model_id and (not quant or q == quant.upper())}
        if not installed:
            raise CliError(f"{wanted} is not installed (see: meitapo models list)")
    choice = choose_reviewer(profile, catalog, main, installed, Preferences(speed=speed), CalibrationStore().load(profile))
    if choice is None and wanted != "auto":
        raise CliError(f"{wanted} cannot review here: not stronger than the model, or too slow on this machine")
    return choice


def _helper_server(choice: ReviewerChoice, profile: HardwareProfile, store: ModelStore, binary: Path) -> LlamaServer:
    a = choice.assignment
    model = store.find(a.model_id, a.quant)
    assert model is not None
    port = free_port()
    command = server_command(
        binary, model.path, a, threads=profile.cpu.physical_cores, port=port, webui=False,
        flags=tuned_flags(profile, a), sampling=full_catalog(store).get(a.model_id).sampling,
        device=launch_devices(profile, a),
    )  # fmt: skip
    return LlamaServer(command, host=DEFAULT_HOST, port=port, log_path=data_dir() / "logs" / f"eval-{a.model_id}.log")


class _EvalMain:
    """The evaluated model making way for its reviewer: the same server, restarted on its port."""

    def __init__(self, server: LlamaServer, slots: Path) -> None:
        self.server, self.slots, self.saved = server, slots, False

    def pause(self) -> None:
        self.slots.mkdir(parents=True, exist_ok=True)
        self.saved = save_slot(self.server.base_url, EVAL_SLOT)
        self.server.stop()

    def resume(self) -> None:
        self.server.start()
        if self.saved:
            restore_slot(self.server.base_url, EVAL_SLOT)
            (self.slots / EVAL_SLOT).unlink(missing_ok=True)

