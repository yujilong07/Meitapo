"""`meitapo engine ...` and `meitapo serve`."""

from __future__ import annotations

import argparse
import signal
import subprocess
from pathlib import Path

import httpx

from meitapo.calibration import CalibrationStore, EngineFlags
from meitapo.cli.common import (
    CliError,
    Progress,
    calibration_for,
    full_catalog,
    launch_devices,
    http_client,
    load_profile,
    make_plan,
)
from meitapo.cli.format import format_assignment, format_sampling
from meitapo.cli.plan_cmd import add_speed_argument
from meitapo.download import DownloadError
from meitapo.engines.bench import bench_result, measure
from meitapo.engines.devices import missing_libraries, no_gpu_note
from meitapo.engines.llamacpp import (
    EngineError,
    EngineInstall,
    Variant,
    choose_variant,
    cuda_runtimes,
    install,
    install_best,
    installed_engine,
    system_libraries,
)
from meitapo.engines.server import (
    DEFAULT_HOST,
    LlamaServer,
    free_port,
    killed_for_memory,
    port_is_free,
    server_command,
)
from meitapo.engines.tuning import candidates, fastest, step_seconds
from meitapo.hardware import detect
from meitapo.hardware.types import GiB, HardwareProfile
from meitapo.models.store import InstalledModel, ModelStore
from meitapo.paths import data_dir
from meitapo.planner import Assignment, NoFeasiblePlan, Preferences, SpeedPreference, assign
from meitapo.planner.planner import raised_reserve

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

    bench = commands.add_parser("bench", help="measure a model's real speed here and calibrate the planner")
    bench.add_argument("--model", help="an installed model id (default: the plan's model for --role)")
    bench.add_argument("--quant", help="which installed quant of --model")
    bench.add_argument("--role", choices=["main", "guard", "reviewer"], default="main")
    bench.add_argument("--prompt-tokens", type=int, default=1024, help="long-context prompt length (default: 1024)")
    bench.add_argument("--generate", type=int, default=48, help="tokens generated per run (default: 48)")
    bench.add_argument(
        "--tune", action="store_true",
        help="first try the engine settings that can matter here and keep the fastest (takes a few times longer)",
    )  # fmt: skip
    add_speed_argument(bench)
    bench.set_defaults(handler=run_bench)


def run_install(args: argparse.Namespace) -> int:
    profile = detect()  # the hardware itself, not what the current build can see
    libraries = system_libraries(profile.os)  # a CUDA or ROCm runtime already set up here
    variant = Variant(args.variant) if args.variant else choose_variant(profile, libraries)
    print(f"Installing llama.cpp ({variant} build for {profile.os}/{profile.cpu.arch})")
    try:
        with http_client() as client:
            if args.variant:
                engine = install(
                    client, profile, variant, progress=Progress("llama.cpp"), cuda_majors=cuda_runtimes(libraries)
                )
            else:
                engine = install_best(client, profile, progress=Progress("llama.cpp"), libraries=libraries)
    except (EngineError, DownloadError, httpx.HTTPError) as exc:
        raise CliError(str(exc)) from exc
    for note in engine.notes:
        print(f"  ! {note.message}")
    print(f"  {engine.tag} ({engine.variant}) installed: {engine.server}")
    _print_devices(engine)
    if not engine.sees_its_gpu:
        assert engine.backend is not None
        print(f"  ! {no_gpu_note(engine.variant, engine.backend, missing_libraries(engine.root, engine.backend)).message}")
    return 0


def _print_devices(engine: EngineInstall) -> None:
    if engine.devices is None:
        print("  devices: unknown (the build could not be asked)")
    elif not engine.devices:
        print("  devices: none (the CPU only)")
    else:
        print("  devices: " + "; ".join(f"{d.name} {d.description}" for d in engine.devices))


def run_status(args: argparse.Namespace) -> int:
    engine = installed_engine()
    if engine is None:
        print("llama.cpp is not installed. Run: meitapo engine install")
        return 1
    print(f"llama.cpp {engine.tag} ({engine.variant}): {engine.server}")
    _print_devices(engine)
    try:
        out = subprocess.run([str(engine.server), "--version"], capture_output=True, text=True, timeout=30)
        version = (out.stdout + out.stderr).strip().splitlines()
        print("  " + (version[-2] if len(version) >= 2 else "\n  ".join(version)))
    except (OSError, subprocess.SubprocessError) as exc:
        raise CliError(f"llama-server does not run: {exc}") from exc
    return 0


def resolve_target(args: argparse.Namespace) -> tuple[InstalledModel, Assignment]:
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
            if getattr(args, "context", None):  # eval --context: the work gets this, no more
                prefs = prefs.model_copy(update={"agent_context": args.context, "max_context": args.context})
            return model, assign(profile, catalog, model.id, model.quant, prefs, calibration_for(profile))
        except NoFeasiblePlan as exc:
            raise CliError(str(exc)) from exc

    result = make_plan(profile, catalog, args.speed, frozenset((m.id, m.quant) for m in store.list()))
    chosen = {"main": result.main, "guard": result.guard, "reviewer": result.reviewer}[args.role]
    if chosen is None:
        raise CliError(f"the plan has no separate {args.role} model; serve --role main instead")
    found = store.find(chosen.model_id, chosen.quant)
    if found is None:
        raise CliError(
            f"{chosen.model_id} {chosen.quant} is not downloaded. "
            f"Run: meitapo models pull {chosen.model_id} --quant {chosen.quant}"
        )
    return found, chosen


def tuned_flags(profile: HardwareProfile, assignment: Assignment) -> EngineFlags | None:
    """The engine settings `meitapo bench --tune` found fastest for runs like this one."""
    calibration = calibration_for(profile)
    return calibration.flags_for(assignment.placement.value, assignment.kv_cache_type) if calibration else None


def _tune(
    args: argparse.Namespace, server_path: Path, model_path: Path, assignment: Assignment, profile: HardwareProfile,
    log: Path,
) -> EngineFlags:  # fmt: skip
    """Run each candidate setting once and keep the one with the fastest agent step."""
    threads = profile.cpu.physical_cores
    options = candidates(assignment.placement.value, assignment.kv_cache_type, threads, profile.cpu.logical_cores)
    if len(options) == 1:
        return options[0]
    print(f"Trying {len(options)} engine settings (one measurement each):")
    tried = []
    for index, flags in enumerate(options, 1):
        print(f"  [{index}/{len(options)}] {flags.describe(threads)}")
        port = free_port()
        command = server_command(
            server_path, model_path, assignment, threads=threads, port=port, webui=False, flags=flags,
            device=launch_devices(profile, assignment),
        )  # fmt: skip
        try:
            with LlamaServer(command, host=DEFAULT_HOST, port=port, log_path=log) as server, http_client() as client:
                speeds = measure(
                    client, server.base_url, long_prompt_tokens=args.prompt_tokens, generate=args.generate, rounds=1,
                    on_gpu=assignment.gpu_layers > 0,
                )  # fmt: skip
        except (EngineError, httpx.HTTPError) as exc:
            print(f"      did not run: {exc}")
            continue
        tried.append((flags, speeds))
        print(
            f"      prompts {speeds.prefill_tps:.1f} tok/s, generation {speeds.long_decode_tps:.1f} tok/s"
            f" -> {step_seconds(speeds):.1f} s per agent step"
        )
    if not tried:
        raise CliError("no engine setting ran; see the log: " + str(log))
    best = fastest(tried)
    slowest = max(step_seconds(speeds) for _, speeds in tried)
    gain = 1 - step_seconds(dict(tried)[best]) / slowest
    CalibrationStore().set_flags(profile, assignment.placement.value, assignment.kv_cache_type, best)
    print(f"Fastest here: {best.describe(threads)} ({gain:.0%} faster than the slowest). Saved; the app uses it.")
    return best


def _raise_keyboard_interrupt(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt


def run_serve(args: argparse.Namespace) -> int:
    engine = installed_engine()
    if engine is None:
        raise CliError("llama.cpp is not installed. Run: meitapo engine install")
    model, assignment = resolve_target(args)
    port = args.port if port_is_free(args.port, args.host) else free_port(args.host)
    profile = load_profile(None)
    spec = full_catalog(ModelStore()).get(model.id)
    command = server_command(
        engine.server, model.path, assignment, threads=profile.cpu.physical_cores, host=args.host, port=port,
        webui=not args.no_webui, flags=tuned_flags(profile, assignment), sampling=spec.sampling,
        device=launch_devices(profile, assignment),
    )  # fmt: skip
    log = data_dir() / "logs" / f"llama-server-{assignment.model_id}.log"
    server = LlamaServer(command, host=args.host, port=port, log_path=log)

    # Treat `kill` / closing the terminal like Ctrl-C, so `finally` stops the server.
    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)
    print(f"Starting {format_assignment(assignment)}")
    print(f"  sampling: {format_sampling(spec)}")
    print(f"  log: {log}")
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        print("  ! listening beyond this computer, with no password: anyone on the network can use it")
    try:
        server.start()
        print(f"Ready: {server.base_url}  (chat page in the browser; OpenAI-compatible API at {server.base_url}/v1)")
        print("Press Ctrl-C to stop.")
        code = server.wait()
        if killed_for_memory(code):
            reserve = raised_reserve(profile, calibration_for(profile))
            CalibrationStore().set_ram_reserve(profile, reserve)
            raise CliError(
                "the system stopped the model: memory ran out. From now on "
                f"{reserve / GiB:.1f} GiB of RAM is kept free for other programs; start it again "
                "(it may pick a shorter context or a smaller model)"
            )
        raise CliError(f"llama-server stopped by itself (code {code}):\n{server.log_tail()}")
    except EngineError as exc:
        raise CliError(str(exc)) from exc
    except KeyboardInterrupt:
        print("\nStopping...")
        return 0
    finally:
        server.stop()


def run_bench(args: argparse.Namespace) -> int:
    engine = installed_engine()
    if engine is None:
        raise CliError("llama.cpp is not installed. Run: meitapo engine install")
    model, assignment = resolve_target(args)
    profile = load_profile(None)
    spec = full_catalog(ModelStore()).get(assignment.model_id)
    threads = profile.cpu.physical_cores
    log = data_dir() / "logs" / f"llama-server-{assignment.model_id}.log"
    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)

    print(f"Benchmarking {format_assignment(assignment)}")
    print("  Close heavy programs for steadier numbers. On a slow CPU this takes a few minutes.")
    flags = tuned_flags(profile, assignment)
    if args.tune:
        flags = _tune(args, engine.server, model.path, assignment, profile, log)
    port = free_port()
    command = server_command(
        engine.server, model.path, assignment, threads=threads, port=port, webui=False, flags=flags,
        device=launch_devices(profile, assignment),
    )  # fmt: skip
    try:
        with LlamaServer(command, host=DEFAULT_HOST, port=port, log_path=log) as server, http_client() as client:
            speeds = measure(
                client,
                server.base_url,
                long_prompt_tokens=args.prompt_tokens,
                generate=args.generate,
                on_gpu=assignment.gpu_layers > 0,
                on_step=lambda msg: print(f"  ... {msg}"),
            )
    except (EngineError, httpx.HTTPError) as exc:
        raise CliError(f"benchmark failed: {exc}") from exc

    result = bench_result(spec, assignment, speeds, threads=threads, flags=flags)
    calibration = CalibrationStore().add(profile, result)
    print("Measured")
    print(f"  generation, short context:        {speeds.short_decode_tps:6.1f} tok/s")
    print(f"  generation, {speeds.long_context:5.0f} tokens of context: {speeds.long_decode_tps:6.1f} tok/s")
    print(f"  prompt processing ({speeds.prompt_tokens} tokens):  {speeds.prefill_tps:6.1f} tok/s")
    print("Derived")
    print(f"  weight bandwidth:    {result.weight_bandwidth_gbs:6.1f} GB/s")
    attention = result.attention_bandwidth_gbs
    print(f"  attention bandwidth: {attention:6.1f} GB/s" if attention else "  attention bandwidth: (too noisy to tell)")
    print(f"  prefill rate:        {result.prefill_rate:6.1f} billion params x tok/s")
    pool = result.placement.upper()
    if result.placement == "split" and calibration.calibrates(result):
        cost = (calibration.split_token_seconds or 0.0) * 1000
        print(f"Saved. Splitting a model between GPU and CPU costs {cost:.1f} ms per token here; plans count it.")
        if (copy := calibration.split_prompt_seconds_per_gb) is not None:
            print(f"  A prompt is read on the GPU: each GB kept in RAM adds {copy * 1000:.2f} ms per prompt token.")
    elif result.placement == "split":
        print("Saved. A split is costed once the CPU and the GPU were each measured alone.")
    elif not calibration.calibrates(result):
        print(f"Saved. Plans keep the {pool} figures from a bigger model's benchmark.")
    elif (fixed := getattr(calibration, f"{result.placement}_token_seconds")) is not None:
        bandwidth = getattr(calibration, f"{result.placement}_bandwidth_gbs")
        print(f"Saved. From models of different sizes: {pool} {bandwidth:.0f} GB/s and {fixed * 1000:.1f} ms per token.")
    else:
        print(f"Saved. Plans now use these {pool} figures.")
    return 0
