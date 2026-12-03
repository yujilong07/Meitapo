"""The model authors' sampling settings: found for any model, used for every request."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from gguf_writer import dense_model
from test_store import FILES, REPO, FakeHub

from meitapo.catalog import Catalog
from meitapo.catalog.spec import ModelSpec, Sampling
from meitapo.engines.server import server_command
from meitapo.models.hub import fetch_sampling, find_quant, list_quants
from meitapo.models.sampling import from_gguf, from_generation_config
from meitapo.models.store import ModelStore, with_installed

QWEN = {"do_sample": True, "temperature": 0.6, "top_p": 0.95, "top_k": 20, "eos_token_id": 1}


# --- reading them --------------------------------------------------------------


def test_the_gguf_header_says_how_to_sample():
    metadata = {"general.sampling.temp": 0.7, "general.sampling.top_k": 40, "general.sampling.top_p": 0.8}
    assert from_gguf(metadata) == Sampling(temperature=0.7, top_k=40, top_p=0.8)
    assert from_gguf({"general.name": "x"}) is None


def test_a_generation_config_fills_gaps_as_transformers_does():
    assert from_generation_config(QWEN) == Sampling(temperature=0.6, top_p=0.95, top_k=20, min_p=0.0)
    # gpt-oss publishes only do_sample: transformers' defaults are the authors' setup.
    assert from_generation_config({"do_sample": True}) == Sampling(temperature=1.0, top_p=1.0, top_k=50, min_p=0.0)


@pytest.mark.parametrize(
    "config",
    [
        {},  # phi-4: nothing published
        {"temperature": 0.7},  # sampling off: transformers would decode greedily
        {"do_sample": True, "temperature": -1},  # nonsense
    ],
)
def test_no_recommendation_is_none(config: dict):
    assert from_generation_config(config) is None


# --- finding them on the hub -------------------------------------------------------


def hub(routes: dict[str, httpx.Response | dict]) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        found = routes.get(request.url.path)
        if found is None:
            return httpx.Response(404)
        return found if isinstance(found, httpx.Response) else httpx.Response(200, json=found)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_a_gguf_repo_points_to_its_base_model_for_the_settings():
    client = hub({
        "/api/models/someone/Qwen3-1.7B-GGUF": {"cardData": {"base_model": ["Qwen/Qwen3-1.7B"]}},
        "/Qwen/Qwen3-1.7B/resolve/main/generation_config.json": QWEN,
    })  # fmt: skip
    sampling, source = fetch_sampling(client, "someone/Qwen3-1.7B-GGUF")
    assert source == "Qwen/Qwen3-1.7B" and sampling.top_k == 20


def test_the_repos_own_settings_come_first():
    client = hub({
        "/org/M/resolve/main/generation_config.json": {"do_sample": True, "temperature": 0.3},
        "/api/models/org/M": {"cardData": {"base_model": "org/Base"}},
        "/org/Base/resolve/main/generation_config.json": QWEN,
    })  # fmt: skip
    assert fetch_sampling(client, "org/M") == (Sampling(temperature=0.3, top_p=1.0, top_k=50, min_p=0.0), "org/M")


@pytest.mark.parametrize(
    "routes",
    [
        {},  # nothing anywhere
        {"/api/models/org/M": {"cardData": {"base_model": "org/Gated"}},
         "/org/Gated/resolve/main/generation_config.json": httpx.Response(401)},  # fmt: skip
        {"/api/models/org/M": httpx.Response(200, text="not json")},
    ],
)
def test_finding_nothing_is_no_recommendation_never_an_error(routes: dict):
    assert fetch_sampling(hub(routes), "org/M") is None


def test_an_unreachable_hub_is_no_recommendation():
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    assert fetch_sampling(httpx.Client(transport=httpx.MockTransport(offline)), "org/M") is None


# --- keeping them with the model -----------------------------------------------------


class HubWithBase(FakeHub):
    """The fake hub, plus a base model with a generation_config.json."""

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/api/models/{REPO}" and "blobs" not in request.url.params:
            return httpx.Response(200, json={"cardData": {"base_model": "org/Tiny"}})
        if request.url.path == "/org/Tiny/resolve/main/generation_config.json":
            return httpx.Response(200, json=QWEN)
        return super().__call__(request)


def test_pull_keeps_the_settings_with_the_model(tmp_path: Path):
    store = ModelStore(tmp_path)
    with HubWithBase(FILES).client() as client:
        installed = store.pull(client, find_quant(list_quants(client, REPO), "Q4_K_M"))
    assert installed.spec.sampling == Sampling(temperature=0.6, top_p=0.95, top_k=20, min_p=0.0)
    assert installed.spec.sampling_from == "hf:org/Tiny"
    assert ModelStore(tmp_path).find(installed.id).spec.sampling == installed.spec.sampling  # persisted


def test_the_header_wins_over_the_repo(tmp_path: Path):
    files = {"Tiny-Q4_K_M.gguf": dense_model(**{"general.sampling.temp": 0.5})}
    store = ModelStore(tmp_path)
    with HubWithBase(files).client() as client:
        installed = store.pull(client, find_quant(list_quants(client, REPO), "Q4_K_M"))
    assert installed.spec.sampling == Sampling(temperature=0.5) and installed.spec.sampling_from == "gguf"


def test_a_model_installed_without_settings_gets_them_later(tmp_path: Path):
    store = ModelStore(tmp_path)
    with FakeHub(FILES).client() as client:  # the hub had nothing then
        installed = store.pull(client, find_quant(list_quants(client, REPO), "Q4_K_M"))
    assert installed.spec.sampling is None
    with HubWithBase(FILES).client() as client:
        updated = store.add_sampling(client, installed)
    assert updated.spec.sampling_from == "hf:org/Tiny"
    assert store.find(installed.id).spec.sampling == updated.spec.sampling


def test_an_imported_file_only_has_what_its_header_says(tmp_path: Path):
    path = tmp_path / "Mine-Q4_K_M.gguf"
    path.write_bytes(dense_model())
    store = ModelStore(tmp_path / "models")
    installed = store.import_file(path)
    assert installed.spec.sampling is None
    assert store.add_sampling(httpx.Client(), installed) == installed  # local: no repo to ask


def test_the_catalog_corrects_what_the_model_says(tmp_path: Path):
    store = ModelStore(tmp_path)
    with HubWithBase(FILES).client() as client:
        installed = store.pull(client, find_quant(list_quants(client, REPO), "Q4_K_M"))
    fix = Sampling(temperature=0.6, top_p=0.9)
    entry = ModelSpec(
        id=installed.id, name="Tiny", family="tiny", params_b=1, layers=4, kv_heads=2, head_dim=8,
        context_max=8192, sampling=fix, sampling_from="catalog",
    )  # fmt: skip
    merged = with_installed(Catalog([entry]), store.list()).get(installed.id)
    assert merged.sampling == fix and merged.sampling_from == "catalog"
    plain = with_installed(Catalog([entry.model_copy(update={"sampling": None, "sampling_from": None})]), store.list())
    assert plain.get(installed.id).sampling_from == "hf:org/Tiny"  # no correction: the model's own


def test_catalog_entries_with_settings_say_they_come_from_the_catalog():
    llama = Catalog.load_default().get("llama-3.1-8b")
    assert llama.sampling is not None and llama.sampling_from == "catalog"


# --- using them ----------------------------------------------------------------------


def test_the_server_starts_with_the_models_settings(tmp_path: Path):
    assignment = _assignment()
    sampling = Sampling(temperature=0.6, top_p=0.95, top_k=20, min_p=0.0)
    command = server_command(Path("llama-server"), Path("m.gguf"), assignment, threads=4, port=1, sampling=sampling)
    joined = " ".join(command)
    assert "--temp 0.6 --top-p 0.95 --top-k 20 --min-p 0" in joined
    bare = server_command(Path("llama-server"), Path("m.gguf"), assignment, threads=4, port=1)
    assert "--temp" not in bare  # no recommendation: llama.cpp's defaults (or the header's)


def _assignment():
    from conftest import load_profile

    from meitapo.planner import Preferences, assign

    catalog = Catalog.load_default()
    return assign(load_profile("laptop_cpu_only_8gb"), catalog, "qwen3-0.6b", "Q4_K_M", Preferences(), None)
