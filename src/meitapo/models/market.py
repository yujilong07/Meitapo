"""The model store: models a user can install, and how each would run on this machine.

A model comes from the catalog (known models, judged without the network) or from a
search of Hugging Face (any GGUF repo: its files are listed, and one file's header is
read over HTTP ranges, so its architecture is known without downloading it). Every
quantisation is judged by the planner (`assign`): whether it fits in the memory free
now with a context long enough for the work (`Preferences.min_context`), where it runs,
how long a context it gets and how fast it writes. One is
recommended: the best quality that reaches the speed the user chose, else the fastest
that fits.

Network code takes an `httpx.Client`; it only talks to Hugging Face.
"""

from __future__ import annotations

import re
from collections import defaultdict

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.catalog import Catalog
from meitapo.catalog.estimate import compute_overhead_bytes, kv_cache_bytes, model_quant_quality, weight_bytes
from meitapo.catalog.spec import ModelSpec
from meitapo.calibration import Calibration
from meitapo.hardware import HardwareProfile
from meitapo.models.hub import HF_URL, HubError, RemoteQuant, list_quants, remote_spec
from meitapo.planner.measuring import was_measured
from meitapo.planner.planner import SPEED_TARGET_TPS, NoFeasiblePlan, Preferences, assign, plan

SEARCH_LIMIT = 24
# "owner/name": what Hugging Face allows in a repo id; anything else never reaches a URL.
REPO_RE = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[\w.-]{1,96}$")


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Listing(_Frozen):
    """A search result: a repo with GGUF files."""

    repo: str
    downloads: int = 0
    likes: int = 0
    updated: str = ""
    license: str | None = None
    gated: bool = False  # the authors ask for an agreement first: it cannot be downloaded here


class Fit(_Frozen):
    """How one quantisation would run here."""

    quant: str
    size_bytes: int
    fits: bool
    placement: str | None = None  # "gpu", "split", "cpu"; None when it does not fit
    gpu_layers: int = 0
    total_layers: int = 0
    cpu_expert_layers: int = 0  # MoE: layers whose experts stay on the CPU
    context: int = 0
    est_decode_tps: float = 0.0
    measured: bool = False  # the speed comes from a measurement on this machine, not an estimate
    needed_bytes: int | None = None  # memory it needs, when it does not fit
    quality: float = 0.0  # 0..1, from the bits per weight
    recommended: bool = False
    installed: bool = False


class Offer(_Frozen):
    """A model and each of its quantisations, judged for this machine."""

    model_id: str
    name: str
    repo: str | None
    params_b: float
    context_max: int
    source: str  # "catalog" or "hf"
    fits: tuple[Fit, ...]
    main: bool = True  # it can be the main model (a guard or reviewer model cannot)
    top: bool = False  # the planner's own pick for this machine (catalog offers)

    @property
    def best(self) -> Fit | None:
        return next((f for f in self.fits if f.recommended), None)


def valid_repo(repo: str) -> bool:
    return bool(REPO_RE.match(repo)) and ".." not in repo


def identity(catalog: Catalog, repo: str) -> ModelSpec | None:
    """The catalog's entry for a repo it downloads from: a model installed from that repo
    is registered under the catalog's id, name and roles (`ModelStore.pull`)."""
    return next((m for m in catalog if m.gguf_repo == repo), None)


def search(client: httpx.Client, query: str, limit: int = SEARCH_LIMIT) -> list[Listing]:
    """Hugging Face repos with GGUF files matching `query`, most downloaded first."""
    params = {"filter": "gguf", "sort": "downloads", "direction": "-1", "limit": str(limit)}
    if query.strip():
        params["search"] = " ".join(query.split())[:100]
    response = client.get(f"{HF_URL}/api/models", params=params)
    response.raise_for_status()
    found: list[Listing] = []
    for item in response.json():
        repo = item.get("id") or item.get("modelId") or ""
        if not valid_repo(repo) or item.get("private"):
            continue
        tags = item.get("tags") or []
        license_ = next((t.split(":", 1)[1] for t in tags if isinstance(t, str) and t.startswith("license:")), None)
        found.append(
            Listing(
                repo=repo,
                downloads=int(item.get("downloads") or 0),
                likes=int(item.get("likes") or 0),
                updated=str(item.get("lastModified") or item.get("createdAt") or ""),
                license=license_,
                gated=bool(item.get("gated")),
            )
        )
    return found


def remote_offer(
    client: httpx.Client,
    repo: str,
    profile: HardwareProfile,
    prefs: Preferences,
    calibration: Calibration | None = None,
    installed: set[tuple[str, str]] | None = None,
    catalog: Catalog | None = None,
) -> Offer:
    """A repo's model, judged for this machine. Several models in one repo: the base one
    (the shortest name), as `find_quant` picks it. A repo the catalog knows is offered under
    the catalog's id, the one its download is installed under."""
    if not valid_repo(repo):
        raise HubError(f"not a Hugging Face repo id: {repo!r}")
    groups: dict[str, list[RemoteQuant]] = defaultdict(list)
    for quant in list_quants(client, repo):
        groups[quant.model_id].append(quant)
    if not groups:
        raise HubError(f"{repo} has no GGUF files llama.cpp can load")
    model_id = min(groups, key=len)
    quants = sorted(groups[model_id], key=lambda q: q.size)
    known = identity(catalog, repo) if catalog is not None else None
    header = remote_spec(client, quants[0], model_id=known.id if known else model_id)  # the same in each
    update: dict[str, object] = {
        "quants": tuple(q.quant for q in quants),
        "file_size_gb": {q.quant: q.size / 1e9 for q in quants},
        "gguf_repo": repo,
    }
    if known is not None:
        update |= {"name": known.name, "family": known.family, "quality": known.quality, "roles": known.roles}
    spec = header.model_copy(update=update)
    return offer(spec, profile, prefs, calibration, installed, source="hf")


def offer(
    spec: ModelSpec,
    profile: HardwareProfile,
    prefs: Preferences,
    calibration: Calibration | None = None,
    installed: set[tuple[str, str]] | None = None,
    source: str = "catalog",
) -> Offer:
    """`spec`'s quantisations, each judged by the planner, one recommended."""
    catalog = Catalog([spec])
    judged = [_fit(profile, catalog, spec, quant, prefs, calibration) for quant in spec.quants]
    target = SPEED_TARGET_TPS[prefs.speed]
    fitting = [f for f in judged if f.fits]
    fast = [f for f in fitting if f.est_decode_tps >= target]
    best = (
        max(fast, key=lambda f: (f.quality, f.est_decode_tps))
        if fast
        else max(fitting, key=lambda f: f.est_decode_tps, default=None)
    )
    have = installed or set()
    fits = tuple(
        f.model_copy(update={"recommended": f is best, "installed": (spec.id, f.quant) in have}) for f in judged
    )
    return Offer(
        model_id=spec.id,
        name=spec.name,
        repo=spec.gguf_repo,
        params_b=spec.params_b,
        context_max=spec.context_max,
        source=source,
        fits=fits,
        main="main" in spec.roles,
    )


def catalog_offers(
    catalog: Catalog,
    profile: HardwareProfile,
    prefs: Preferences,
    calibration: Calibration | None = None,
    installed: set[tuple[str, str]] | None = None,
) -> list[Offer]:
    """The catalog's main models for this machine: the planner's pick first, then those
    that reach the speed asked for, then those that fit but write slower, each group the
    strongest first; the models that do not fit last, the smallest first. A model of an
    old generation is left out (`Catalog.for_role`); installed, it is in its own list."""
    try:
        chosen = plan(profile, catalog, prefs, calibration, frozenset(installed or ())).main
        pick: tuple[str, str] | None = (chosen.model_id, chosen.quant)
    except NoFeasiblePlan:
        pick = None
    target = SPEED_TARGET_TPS[prefs.speed]
    offers = []
    for spec in catalog.for_role("main"):
        judged = offer(spec, profile, prefs, calibration, installed)
        if pick is not None and pick[0] == spec.id:
            # The planner's quantisation is the one shown (it weighed context and speed).
            fits = tuple(f.model_copy(update={"recommended": f.quant == pick[1]}) for f in judged.fits)
            judged = judged.model_copy(update={"top": True, "fits": fits})
        offers.append(judged)

    def rank(o: Offer) -> tuple[int, float]:
        spec = catalog.get(o.model_id)
        best = o.best
        if best is None:
            return (3, spec.params_b)
        strength = -model_quant_quality(spec, best.quant) * spec.params_b
        return (0 if o.top else 1 if best.est_decode_tps >= target else 2, strength)

    return sorted(offers, key=rank)


def _fit(
    profile: HardwareProfile,
    catalog: Catalog,
    spec: ModelSpec,
    quant: str,
    prefs: Preferences,
    calibration: Calibration | None,
) -> Fit:
    size = weight_bytes(spec, quant)
    quality = model_quant_quality(spec, quant)
    try:
        a = assign(profile, catalog, spec.id, quant, prefs, calibration)
        if a.context < min(prefs.min_context, spec.context_max):
            raise NoFeasiblePlan("too short a context for the work")  # it runs, but not a task
    except NoFeasiblePlan:
        needed = size + kv_cache_bytes(spec, "q8_0", prefs.min_context) + compute_overhead_bytes(spec, quant)
        return Fit(quant=quant, size_bytes=size, fits=False, needed_bytes=needed, quality=quality)
    return Fit(
        quant=quant,
        size_bytes=size,
        fits=True,
        placement=a.placement.value,
        gpu_layers=a.gpu_layers,
        total_layers=a.total_layers,
        cpu_expert_layers=a.cpu_expert_layers,
        context=a.context,
        est_decode_tps=a.est_decode_tps,
        # This very configuration ran here, with all of the machine; any other speed is
        # an estimate (even one scaled from this machine's measurements).
        measured=prefs.share == 100 and was_measured(calibration, a),
        quality=quality,
    )
