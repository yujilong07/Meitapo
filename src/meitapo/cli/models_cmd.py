"""`meitapo models ...`: list, show, pull, import, rm."""

from __future__ import annotations

import argparse
from pathlib import Path

import httpx

from meitapo.catalog import Catalog
from meitapo.catalog.spec import ModelSpec
from meitapo.cli.common import CliError, Progress, full_catalog, http_client, load_profile, make_plan
from meitapo.cli.format import format_installed, format_sampling, gb, spec_toml
from meitapo.cli.plan_cmd import add_speed_argument
from meitapo.models.gguf import GgufError
from meitapo.models.hub import HubError, RemoteQuant, find_quant, list_quants, remote_spec
from meitapo.models.ollama import find_models
from meitapo.download import DownloadError
from meitapo.models.store import InstalledModel, ModelStore

DEFAULT_QUANT = "Q4_K_M"


def register(commands: argparse._SubParsersAction) -> None:
    models = commands.add_parser("models", help="download, import and list models")
    sub = models.add_subparsers(dest="models_command", required=True, metavar="ACTION")

    sub.add_parser("list", help="installed models").set_defaults(handler=run_list)

    show = sub.add_parser("show", help="quantisations in a catalog model's or Hugging Face repo's GGUF files")
    show.add_argument("model", help="catalog id (qwen3-4b) or Hugging Face repo (org/name-GGUF)")
    show.add_argument("--quant", help="also read this quant's header remotely and print a catalog entry")
    show.set_defaults(handler=run_show)

    pull = sub.add_parser("pull", help="download a model from Hugging Face")
    pull.add_argument("model", nargs="?", help="catalog id or Hugging Face repo")
    pull.add_argument("--quant", help=f"quantisation (default: the plan's choice, else {DEFAULT_QUANT})")
    pull.add_argument("--plan", action="store_true", help="download every model the current plan uses")
    add_speed_argument(pull)
    pull.set_defaults(handler=run_pull)

    imp = sub.add_parser("import", help="register a GGUF file already on disk, or Ollama's models (no copy)")
    imp.add_argument("path", type=Path, nargs="?", help="the .gguf file (part 1 for split models)")
    imp.add_argument("--ollama", action="store_true", help="register every model Ollama has here")
    imp.add_argument("--id", help="model id (default: from the file name)")
    imp.add_argument(
        "--roles", default="main,reviewer", help="comma-separated roles: main, guard, reviewer (default: main,reviewer)"
    )
    imp.set_defaults(handler=run_import)

    rm = sub.add_parser("rm", help="remove an installed model (deletes downloaded files)")
    rm.add_argument("model")
    rm.add_argument("--quant")
    rm.set_defaults(handler=run_rm)


def run_list(args: argparse.Namespace) -> int:
    print(format_installed(ModelStore().list()))
    return 0


def _resolve(catalog: Catalog, model: str) -> tuple[str, ModelSpec | None]:
    """Catalog id or repo -> (repo, catalog entry if any)."""
    if "/" in model:
        return model, None
    try:
        spec = catalog.get(model)
    except KeyError:
        raise CliError(f"{model!r} is not in the catalog; pass a Hugging Face repo (org/name) instead") from None
    if not spec.gguf_repo:
        raise CliError(f"{model} has no Hugging Face repo in the catalog")
    return spec.gguf_repo, spec


def _quants(client, repo: str) -> list[RemoteQuant]:
    try:
        quants = list_quants(client, repo)
    except HubError as exc:
        raise CliError(str(exc)) from exc
    if not quants:
        raise CliError(f"{repo} has no GGUF files")
    return quants


def run_show(args: argparse.Namespace) -> int:
    catalog = full_catalog(ModelStore())
    repo, _ = _resolve(catalog, args.model)
    with http_client() as client:
        quants = _quants(client, repo)
        print(f"{repo}:")
        for q in quants:
            parts = f" ({len(q.files)} parts)" if len(q.files) > 1 else ""
            print(f"  {q.quant:<12} {gb(q.size):>10}{parts}")
        if args.quant:
            remote = find_quant(quants, args.quant)
            if remote is None:
                raise CliError(f"{repo} has no {args.quant}")
            print()
            print(spec_toml(remote_spec(client, remote)))
    return 0


def run_pull(args: argparse.Namespace) -> int:
    store = ModelStore()
    catalog = full_catalog(store)
    if args.plan:
        result = make_plan(load_profile(None), catalog, args.speed)
        wanted = [(a.model_id, a.quant) for a in (result.main, result.guard, result.reviewer) if a]
    elif args.model:
        quant = args.quant
        if quant is None and "/" not in args.model:
            result = make_plan(load_profile(None), catalog, args.speed)
            chosen = {a.model_id: a.quant for a in (result.main, result.guard, result.reviewer) if a}
            quant = chosen.get(args.model)
        wanted = [(args.model, quant or DEFAULT_QUANT)]
    else:
        raise CliError("name a model, or use --plan")

    with http_client() as client:
        for model, quant in wanted:
            repo, identity = _resolve(catalog, model)
            existing = store.find(identity.id, quant) if identity else None
            if existing:
                print(f"{identity.id} {quant}: already installed")
                _fill_sampling(store, client, existing)
                continue
            remote = find_quant(_quants(client, repo), quant)
            if remote is None:
                raise CliError(f"{repo} has no {quant}; see: meitapo models show {model}")
            existing = store.find(remote.model_id, remote.quant) if identity is None else None
            if existing:
                print(f"{remote.model_id} {remote.quant}: already installed")
                _fill_sampling(store, client, existing)
                continue
            print(f"Downloading {model} {remote.quant} from {repo} ({gb(remote.size)})")
            try:
                installed = store.pull(client, remote, identity=identity, progress=Progress(model))
            except (DownloadError, GgufError) as exc:
                raise CliError(str(exc)) from exc
            print(f"  installed: {installed.path}")
            print(f"  sampling: {format_sampling(installed.spec)}")
    return 0


def _fill_sampling(store: ModelStore, client: httpx.Client, model: InstalledModel) -> None:
    """Models downloaded before Meitapo read the authors' sampling settings get them now."""
    if model.spec.sampling is not None:
        return
    updated = store.add_sampling(client, model)
    if updated.spec.sampling is not None:
        print(f"  sampling settings added: {format_sampling(updated.spec)}")


def run_import(args: argparse.Namespace) -> int:
    if args.ollama:
        return _import_ollama()
    if args.path is None:
        raise CliError("name a .gguf file, or use --ollama")
    roles = tuple(r.strip() for r in args.roles.split(",") if r.strip())
    bad = [r for r in roles if r not in ("main", "guard", "reviewer")]
    if bad:
        raise CliError(f"unknown roles: {bad}")
    try:
        installed = ModelStore().import_file(args.path, model_id=args.id, roles=roles)  # type: ignore[arg-type]
    except (FileNotFoundError, GgufError) as exc:
        raise CliError(str(exc)) from exc
    spec = installed.spec
    moe = f", {spec.active_b:.1f}B active" if spec.is_moe else ""
    print(f"Imported {installed.id} {installed.quant}: {spec.name}, {spec.params_b:.1f}B params{moe}, "
          f"{spec.layers} layers, context up to {spec.context_max}")
    return 0


def _import_ollama() -> int:
    found = find_models()
    if not found:
        print("No Ollama models found (or none readable by this user).")
        return 0
    added, skipped = ModelStore().sync_ollama(found)
    for model in added:
        print(f"Registered {model.id} {model.quant}: {model.spec.name}, {model.spec.params_b:.1f}B params")
    for item in skipped:
        print(f"Skipped: {item.describe()}")
    if not added and not skipped:
        print(f"All {len(found)} Ollama models are already registered.")
    return 0


def run_rm(args: argparse.Namespace) -> int:
    try:
        removed = ModelStore().remove(args.model, args.quant)
    except (KeyError, ValueError) as exc:
        raise CliError(str(exc).strip("'\"")) from exc
    action = "deleted" if removed.managed else "unregistered (file kept)"
    print(f"{removed.id} {removed.quant}: {action}")
    return 0
