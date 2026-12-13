"""Local model store: downloaded and imported GGUF files, with their specs.

Layout under the models directory:
    registry.json                 what is installed (specs are read from GGUF headers)
    <org>--<repo>/<file>.gguf     downloads from Hugging Face
Imported files stay where they are; the registry only points at them.
"""

from __future__ import annotations

import builtins
import shutil
import threading
from pathlib import Path

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.catalog import Catalog
from meitapo.catalog.spec import ModelSpec, Role, family_of
from meitapo.download import DownloadError, ProgressFn, RemoteFile, download_file
from meitapo.models.derive import (
    SPLIT_RE,
    merge_parts,
    model_id_from_filename,
    quant_from_filename,
    spec_from_gguf,
)
from meitapo.models.gguf import GgufError, GgufInfo, read_gguf_file
from meitapo.models.hub import RemoteQuant, fetch_sampling, file_url
from meitapo.models.apps import Found
from meitapo.models.ollama import OllamaModel, Skipped, carries_projector, quant_of
from meitapo.paths import models_dir, nearest_existing

DISK_MARGIN_BYTES = 512 * 1024**2
# The registry is read, changed and written whole: one change at a time (the model store
# downloads in its own threads while the runtime installs and imports).
_REGISTRY = threading.RLock()
# One download of a file at a time: the model store and the runtime may both pull the same
# quantisation (the second waits, then finds the files there).
_PULLS: dict[Path, threading.Lock] = {}
_PULLS_GUARD = threading.Lock()


class NotAModel(GgufError):
    """A GGUF file llama.cpp does not run as a model: a vision add-on (mmproj), or a model
    file with one merged in (Ollama's own format)."""


class NoDiskSpace(DownloadError):
    pass


def _pulling(remote: RemoteQuant, root: Path) -> threading.Lock:
    first = (root / remote.repo.replace("/", "--") / remote.files[0].filename).resolve()
    with _PULLS_GUARD:
        return _PULLS.setdefault(first, threading.Lock())


class InstalledModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    spec: ModelSpec  # derived from the file's header
    quant: str
    files: tuple[Path, ...]  # part 1 first
    source: str  # "hf:<repo>", "ollama:<name>" or "local"
    managed: bool  # the store owns the files and deletes them on removal

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def path(self) -> Path:
        return self.files[0]


class _Registry(BaseModel):
    models: list[InstalledModel] = []


class ModelStore:
    def __init__(self, root: Path | None = None) -> None:
        self.root = root or models_dir()
        self.registry_path = self.root / "registry.json"

    # -- registry ------------------------------------------------------------

    def list(self) -> list[InstalledModel]:
        if not self.registry_path.exists():
            return []
        models = _Registry.model_validate_json(self.registry_path.read_text()).models
        return self._place(models) if any(_unplaced(m) for m in models) else models

    def _place(self, models: builtins.list[InstalledModel]) -> builtins.list[InstalledModel]:
        """An install from before the embedding and output matrix were read from its header
        gets them once, from its file (0 where the file does not tell: not read again)."""
        with _REGISTRY:
            placed = []
            for model in models:
                if _unplaced(model):
                    try:
                        read = _spec_from_files(model.files, model.id, model.quant, model.spec.roles)
                        embedding, output = read.embedding_size_gb, read.output_size_gb
                    except (OSError, GgufError, ValueError):
                        embedding, output = {}, {}
                    if model.quant not in embedding:
                        embedding, output = {model.quant: 0.0}, {}  # not told: not read again
                    sizes = {"embedding_size_gb": embedding, "output_size_gb": output}
                    model = model.model_copy(update={"spec": model.spec.model_copy(update=sizes)})
                placed.append(model)
            try:
                self._save(placed)
            except OSError:
                pass  # read-only: placed again next time
            return placed

    def find(self, model_id: str, quant: str | None = None) -> InstalledModel | None:
        for model in self.list():
            if model.id == model_id and (quant is None or model.quant == quant.upper()):
                return model
        return None

    def _save(self, models: builtins.list[InstalledModel]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.registry_path.with_suffix(".tmp")
        tmp.write_text(_Registry(models=models).model_dump_json(indent=2))
        tmp.replace(self.registry_path)

    def _add(self, installed: InstalledModel) -> InstalledModel:
        with _REGISTRY:
            others = [m for m in self.list() if (m.id, m.quant) != (installed.id, installed.quant)]
            self._save([*others, installed])
        return installed

    def remove(self, model_id: str, quant: str | None = None) -> InstalledModel:
        with _REGISTRY:
            return self._remove(model_id, quant)

    def _remove(self, model_id: str, quant: str | None) -> InstalledModel:
        matches = [m for m in self.list() if m.id == model_id and (quant is None or m.quant == quant.upper())]
        if not matches:
            raise KeyError(f"{model_id}{' ' + quant if quant else ''} is not installed")
        if len(matches) > 1:
            raise ValueError(f"{model_id} is installed in several quants; pick one: {[m.quant for m in matches]}")
        target = matches[0]
        if target.managed:
            for file in target.files:
                file.unlink(missing_ok=True)
        self._save([m for m in self.list() if m != target])
        return target

    # -- adding models -------------------------------------------------------

    def import_file(
        self, path: Path, *, model_id: str | None = None, roles: tuple[Role, ...] = ("main", "reviewer")
    ) -> InstalledModel:
        """Register a GGUF file already on disk (no copy). Pass part 1 of a split model.
        Raises FileNotFoundError, GgufError (NotAModel for a vision add-on)."""
        files = _split_parts(path.resolve())
        info = _read_parts(files)
        if info.metadata.get("general.architecture") == "clip":
            raise NotAModel(f"{path.name} is a vision add-on (mmproj), not a model")
        if carries_projector([t.name for t in info.tensors]):
            raise NotAModel(f"{path.name} carries a vision encoder llama.cpp does not load")
        quant = quant_from_filename(path.name) or quant_of(info.metadata) or "CUSTOM"
        spec = spec_from_gguf(
            info, model_id=model_id or model_id_from_filename(path.name), quant=quant,
            file_size=sum(f.stat().st_size for f in files), roles=roles,
        )  # fmt: skip
        return self._add(InstalledModel(spec=spec, quant=quant, files=files, source="local", managed=False))

    def sync_ollama(self, found: tuple[OllamaModel, ...]) -> tuple[builtins.list[InstalledModel], builtins.list[Skipped]]:
        """Register the user's Ollama models where they lie, and forget those Ollama no
        longer has. Returns what was added, and the models that cannot run (and why)."""
        return self.sync_found("ollama", tuple(m.found() for m in found))

    def sync_found(
        self, app: str, found: tuple[Found, ...], catalog: Catalog | None = None
    ) -> tuple[builtins.list[InstalledModel], builtins.list[Skipped]]:
        """Register the models another app keeps here (models/apps.py, models/ollama.py)
        where they lie, and forget those whose files are gone. A model from a repo the
        catalog downloads from takes the catalog's id, name and roles."""
        with _REGISTRY:
            return self._sync_found(app, found, catalog)

    def _sync_found(
        self, app: str, found: tuple[Found, ...], catalog: Catalog | None
    ) -> tuple[builtins.list[InstalledModel], builtins.list[Skipped]]:
        models = self.list()
        kept = [m for m in models if not m.source.startswith(f"{app}:") or all(f.is_file() for f in m.files)]
        known = {m.path.resolve() for m in kept}
        taken = {(m.id, m.quant) for m in kept}
        added: list[InstalledModel] = []
        skipped: list[Skipped] = []
        for model in found:
            if model.files[0].resolve() in known:
                continue
            try:
                info = _read_parts(model.files)
                if info.metadata.get("general.architecture") == "clip":
                    continue  # an image add-on beside a model, not a model
                if carries_projector([t.name for t in info.tensors]):
                    detail = "its file carries a vision encoder llama.cpp does not load"
                    skipped.append(Skipped(name=model.name, reason="vision_in_file", detail=detail, app=app))
                    continue
                quant = quant_from_filename(model.files[0].name) or quant_of(info.metadata) or "CUSTOM"
                identity = _catalog_entry(catalog, model.repo) if catalog is not None and model.repo else None
                model_id = identity.id if identity is not None else model.model_id
                if (model_id, quant) in taken:
                    continue  # the same model and quant installed another way
                size = sum(f.stat().st_size for f in model.files)
                roles = identity.roles if identity is not None else ("main", "reviewer")
                spec = spec_from_gguf(info, model_id=model_id, quant=quant, file_size=size, roles=roles)
            except (OSError, GgufError, ValueError) as exc:
                skipped.append(Skipped(name=model.name, reason="unreadable", detail=str(exc), app=app))
                continue
            if identity is not None:
                spec = spec.model_copy(update={"name": identity.name, "family": identity.family, "quality": identity.quality})
            elif app == "ollama":
                spec = spec.model_copy(update={"name": model.name, "family": family_of(model.name.split("/")[-1])})
            if model.repo:
                spec = spec.model_copy(update={"gguf_repo": model.repo})
            if spec.sampling is None and model.sampling is not None:  # the file's own settings win
                spec = spec.model_copy(update={"sampling": model.sampling, "sampling_from": app})
            added.append(InstalledModel(spec=spec, quant=quant, files=model.files, source=model.source, managed=False))
            taken.add((model_id, quant))
        if added or len(kept) != len(models):
            self._save([*kept, *added])
        return added, skipped

    def pull(
        self,
        client: httpx.Client,
        remote: RemoteQuant,
        *,
        identity: ModelSpec | None = None,
        progress: ProgressFn | None = None,
    ) -> InstalledModel:
        """Download a quantisation from Hugging Face (resumable, checksum-verified).

        `identity` (a catalog entry) supplies id, name, family and roles; the
        architecture always comes from the downloaded header.
        """
        lock = _pulling(remote, self.root)
        while not lock.acquire(timeout=0.5):
            if progress:
                progress(0, remote.size)  # waiting for the other download (it may stop this one)
        try:
            if progress:
                progress(0, remote.size)  # a stop asked while waiting
            return self._pull(client, remote, identity, progress)
        finally:
            lock.release()

    def _pull(
        self, client: httpx.Client, remote: RemoteQuant, identity: ModelSpec | None, progress: ProgressFn | None
    ) -> InstalledModel:
        target_dir = self.root / remote.repo.replace("/", "--")
        _check_disk_space(target_dir, remote.files)
        files = tuple(target_dir / f.filename for f in remote.files)
        done_before = 0
        for remote_file, dest in zip(remote.files, files, strict=True):

            def part_progress(done: int, _total: int, offset: int = done_before) -> None:
                if progress:
                    progress(offset + done, remote.size)

            download_file(client, file_url(remote.repo, remote_file.path), dest, remote_file, part_progress)
            done_before += remote_file.size

        roles = identity.roles if identity else ("main", "reviewer")
        spec = _spec_from_files(files, identity.id if identity else remote.model_id, remote.quant, roles)
        spec = spec.model_copy(update={"gguf_repo": remote.repo})
        if identity:
            spec = spec.model_copy(
                update={"name": identity.name, "family": identity.family, "quality": identity.quality}
            )
        spec = _with_repo_sampling(client, spec, remote.repo)
        return self._add(
            InstalledModel(spec=spec, quant=remote.quant, files=files, source=f"hf:{remote.repo}", managed=True)
        )

    def discard(self, remote: RemoteQuant) -> None:
        """What a stopped download of `remote` left: its partial file and the parts of a
        split model that finished, unless an installed model uses them. The repo's folder
        goes when it is empty (other quantisations stay)."""
        target_dir = self.root / remote.repo.replace("/", "--")
        with _pulling(remote, self.root), _REGISTRY:
            used = {f.resolve() for m in self.list() for f in m.files}
            for remote_file in remote.files:
                dest = target_dir / remote_file.filename
                dest.with_name(dest.name + ".part").unlink(missing_ok=True)
                if dest.exists() and dest.resolve() not in used:
                    dest.unlink()
            try:
                target_dir.rmdir()
            except OSError:
                pass


    def add_sampling(self, client: httpx.Client, model: InstalledModel) -> InstalledModel:
        """Fill in the authors' sampling settings for a model installed without them
        (downloaded before Meitapo read them). Only models from Hugging Face."""
        if model.spec.sampling is not None or not model.source.startswith("hf:"):
            return model
        spec = _with_repo_sampling(client, model.spec, model.source.removeprefix("hf:"))
        return self._add(model.model_copy(update={"spec": spec})) if spec.sampling else model


def _with_repo_sampling(client: httpx.Client, spec: ModelSpec, repo: str) -> ModelSpec:
    """The header's settings win (they came with the very file); else the repo's."""
    if spec.sampling is not None:
        return spec
    found = fetch_sampling(client, repo)
    if found is None:
        return spec
    sampling, source = found
    return spec.model_copy(update={"sampling": sampling, "sampling_from": f"hf:{source}"})


def with_installed(catalog: Catalog, installed: list[InstalledModel]) -> Catalog:
    """The catalog plus installed models. For catalog models the header's
    architecture and the exact file size replace the typed-in estimates."""
    models = {m.id: m for m in catalog}
    for inst in installed:
        size_gb = inst.spec.file_size_gb[inst.quant]
        base = models.get(inst.id)
        if base is None:
            models[inst.id] = inst.spec
            continue
        quants = base.quants if inst.quant in base.quants else (*base.quants, inst.quant)
        merged = inst.spec.model_dump() | {
            "name": base.name,
            "family": base.family,
            "roles": base.roles,
            "quality": base.quality,
            # Kept when installed: the plan recommends the new generation, and the installed
            # model stays the user's to choose (the setup lists it; `assign` plans it).
            "superseded_by": base.superseded_by,
            "quants": quants,
            "file_size_gb": base.file_size_gb | {inst.quant: size_gb},
            # An install from before experts were read: the catalog's figure, if any.
            "expert_size_gb": base.expert_size_gb | inst.spec.expert_size_gb,
            "expert_used_share": inst.spec.expert_used_share or base.expert_used_share,
            "gguf_repo": base.gguf_repo or inst.spec.gguf_repo,
            # The catalog only sets them to correct or fill in what the model says.
            "sampling": base.sampling or inst.spec.sampling,
            "sampling_from": base.sampling_from if base.sampling else inst.spec.sampling_from,
        }
        models[inst.id] = ModelSpec.model_validate(merged)
    return Catalog(models.values())


def _split_parts(first: Path) -> tuple[Path, ...]:
    if not first.is_file():
        raise FileNotFoundError(first)
    match = SPLIT_RE.search(first.name)
    if not match:
        return (first,)
    total = int(match.group(2))
    prefix = first.name[: match.start()]
    parts = tuple(first.with_name(f"{prefix}-{i:05d}-of-{total:05d}.gguf") for i in range(1, total + 1))
    missing = [p.name for p in parts if not p.is_file()]
    if missing:
        raise FileNotFoundError(f"missing parts of a split model: {missing}")
    return parts


def _unplaced(model: InstalledModel) -> bool:
    return model.quant not in model.spec.embedding_size_gb and all(f.is_file() for f in model.files)


def _catalog_entry(catalog: Catalog, repo: str) -> ModelSpec | None:
    """The catalog's model downloaded from this repo (as `models.market.identity`)."""
    return next((m for m in catalog if m.gguf_repo == repo), None)


def _read_parts(files: tuple[Path, ...]) -> GgufInfo:
    try:
        return merge_parts([read_gguf_file(f) for f in files])
    except OSError as exc:
        raise GgufError(f"cannot read {files[0]}: {exc}") from exc


def _spec_from_files(files: tuple[Path, ...], model_id: str, quant: str, roles: tuple[Role, ...]) -> ModelSpec:
    size = sum(f.stat().st_size for f in files)
    return spec_from_gguf(_read_parts(files), model_id=model_id, quant=quant, file_size=size, roles=roles)


def _check_disk_space(target_dir: Path, files: tuple[RemoteFile, ...]) -> None:
    needed = 0
    for f in files:
        dest = target_dir / f.filename
        if dest.exists() and dest.stat().st_size == f.size:
            continue
        part = dest.with_name(dest.name + ".part")
        needed += f.size - (part.stat().st_size if part.exists() else 0)
    free = shutil.disk_usage(nearest_existing(target_dir)).free
    if needed + DISK_MARGIN_BYTES > free:
        raise NoDiskSpace(f"not enough disk space: need {needed / 1e9:.1f} GB, {free / 1e9:.1f} GB free")
