"""Hugging Face Hub: list a repo's GGUF quantisations and read their headers remotely."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from meitapo.catalog.spec import ModelSpec, Role, Sampling
from meitapo.download import RemoteFile
from meitapo.models.derive import (
    AUX_FILE_RE,
    SPLIT_RE,
    merge_parts,
    model_id_from_filename,
    quant_from_filename,
    spec_from_gguf,
)
from meitapo.models.gguf import HttpSource, read_gguf
from meitapo.models.sampling import from_generation_config

HF_URL = "https://huggingface.co"


class HubError(RuntimeError):
    pass


@dataclass(frozen=True)
class RemoteQuant:
    """One quantisation of a model in a repo: a single file or the parts of a split file."""

    repo: str
    quant: str
    files: tuple[RemoteFile, ...]

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def model_id(self) -> str:
        return model_id_from_filename(self.files[0].filename)


def file_url(repo: str, path: str, revision: str = "main") -> str:
    return f"{HF_URL}/{repo}/resolve/{revision}/{quote(path)}"


def list_quants(client: httpx.Client, repo: str) -> list[RemoteQuant]:
    """GGUF quantisations in a repo, smallest first. Incomplete split sets are dropped."""
    response = client.get(f"{HF_URL}/api/models/{repo}", params={"blobs": "true"})
    if response.status_code in (401, 404):
        raise HubError(f"Hugging Face repo {repo!r} not found (or it is private/gated)")
    response.raise_for_status()

    groups: dict[tuple[str, str], list[RemoteFile]] = defaultdict(list)
    for sibling in response.json().get("siblings", []):
        path = sibling["rfilename"]
        filename = path.rsplit("/", 1)[-1]
        if not filename.lower().endswith(".gguf") or AUX_FILE_RE.match(filename):
            continue
        quant = quant_from_filename(filename)
        if quant is None:
            continue
        lfs = sibling.get("lfs") or {}
        groups[(model_id_from_filename(filename), quant)].append(
            RemoteFile(path=path, size=sibling.get("size") or lfs.get("size") or 0, sha256=lfs.get("sha256"))
        )

    quants = []
    for (_, quant), files in groups.items():
        files.sort(key=lambda f: f.path)
        split = SPLIT_RE.search(files[0].filename)
        if split and len(files) != int(split.group(2)):
            continue  # a part is missing
        quants.append(RemoteQuant(repo=repo, quant=quant, files=tuple(files)))
    return sorted(quants, key=lambda q: q.size)


def find_quant(quants: list[RemoteQuant], quant: str) -> RemoteQuant | None:
    """Exact match first, then Unsloth's 'UD-' variant of the same format."""
    for wanted in (quant.upper(), f"UD-{quant.upper()}"):
        matches = [q for q in quants if q.quant == wanted]
        if matches:
            # Several models in one repo: prefer the base one (shortest name).
            return min(matches, key=lambda q: len(q.files[0].filename))
    return None


def fetch_sampling(client: httpx.Client, repo: str) -> tuple[Sampling, str] | None:
    """The authors' sampling settings from a repo's generation_config.json, or else from
    its base model's (GGUF repos rarely have one; the model they were made from does).
    Returns the settings and the repo they came from. Never raises: no answer, a gated
    repo or nothing published all mean "no recommendation"."""
    try:
        for source in (repo, _base_model(client, repo)):
            if source is None:
                continue
            response = client.get(file_url(source, "generation_config.json"), follow_redirects=True)
            if response.status_code != 200:
                continue
            config = response.json()
            sampling = from_generation_config(config) if isinstance(config, dict) else None
            if sampling is not None:
                return sampling, source
    except (httpx.HTTPError, ValueError):
        pass
    return None


def _base_model(client: httpx.Client, repo: str) -> str | None:
    """The model a repo says it was made from (its model card's `base_model`)."""
    response = client.get(f"{HF_URL}/api/models/{repo}")
    if response.status_code != 200:
        return None
    card = response.json().get("cardData") or {}
    base = card.get("base_model")
    if isinstance(base, list):
        base = base[0] if base else None
    return base if isinstance(base, str) and base != repo else None


def remote_spec(
    client: httpx.Client,
    remote: RemoteQuant,
    *,
    model_id: str | None = None,
    roles: tuple[Role, ...] = ("main", "reviewer"),
) -> ModelSpec:
    """Read every part's header over HTTP ranges and derive the model spec."""
    parts = [read_gguf(HttpSource(client, file_url(remote.repo, f.path))) for f in remote.files]
    return spec_from_gguf(
        merge_parts(parts),
        model_id=model_id or remote.model_id,
        quant=remote.quant,
        file_size=remote.size,
        roles=roles,
        gguf_repo=remote.repo,
    )
