from __future__ import annotations

import httpx
import pytest
from conftest import load_profile
from gguf_writer import dense_model
from test_store import REPO, FakeHub

from meitapo.catalog import Catalog
from meitapo.models.hub import HubError
from meitapo.models.market import catalog_offers, remote_offer, search, valid_repo
from meitapo.planner import Preferences

LAPTOP = "laptop_rtx4060_intel_16gb"
MODEL = dense_model(layers=4)


class SizedHub(FakeHub):
    """A hub whose files claim the sizes given (the headers are real and tiny)."""

    def __init__(self, files: dict[str, bytes], sizes: dict[str, int]) -> None:
        super().__init__(files)
        self.sizes = sizes

    def siblings(self) -> list[dict]:
        return [{**s, "size": self.sizes.get(s["rfilename"], s["size"]), "lfs": {}} for s in super().siblings()]


def test_search_lists_public_gguf_repos_with_their_license():
    seen: list[httpx.Request] = []

    def hub(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=[
            {"id": "unsloth/Qwen3-8B-GGUF", "downloads": 900, "likes": 40, "tags": ["gguf", "license:apache-2.0"]},
            {"id": "someone/private-GGUF", "private": True},
            {"id": "../etc/passwd"},
            {"id": "org/Gated-GGUF", "gated": "auto", "tags": []},
        ])  # fmt: skip

    with httpx.Client(transport=httpx.MockTransport(hub)) as client:
        found = search(client, "  qwen3   coder ")
    assert [f.repo for f in found] == ["unsloth/Qwen3-8B-GGUF", "org/Gated-GGUF"]
    assert found[0].license == "apache-2.0" and found[0].downloads == 900 and found[1].gated
    params = seen[0].url.params
    assert (seen[0].url.host, params["filter"], params["search"]) == ("huggingface.co", "gguf", "qwen3 coder")


@pytest.mark.parametrize("repo", ["org/Model-GGUF", "a/b.c_d-1"])
def test_a_repo_id_is_owner_and_name(repo: str):
    assert valid_repo(repo)


@pytest.mark.parametrize("repo", ["", "org", "org/a/b", "../x", "org/..", "org/a b", "/org/a", "org/a?x=1"])
def test_anything_else_never_reaches_a_url(repo: str):
    assert not valid_repo(repo)
    with pytest.raises(HubError):
        remote_offer(httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500))), repo,
                     load_profile(LAPTOP), Preferences())  # fmt: skip


def test_each_quant_of_a_repo_is_judged_for_this_machine():
    files = {"Tiny-Q4_K_M.gguf": MODEL, "Tiny-Q8_0.gguf": MODEL, "Tiny-F16.gguf": MODEL}
    sizes = {"Tiny-Q4_K_M.gguf": 2 * 10**9, "Tiny-Q8_0.gguf": 4 * 10**9, "Tiny-F16.gguf": 200 * 10**9}
    hub = SizedHub(files, sizes)
    with hub.client() as client:
        got = remote_offer(client, REPO, load_profile(LAPTOP), Preferences(), installed={("tiny", "Q8_0")})
    by = {f.quant: f for f in got.fits}
    assert (got.model_id, got.source, got.repo) == ("tiny", "hf", REPO)
    assert by["Q4_K_M"].fits and by["Q8_0"].fits and not by["F16"].fits
    assert by["F16"].needed_bytes and by["F16"].needed_bytes > 200 * 10**9
    # The best quality that reaches the speed asked for: Q8_0 writes too slowly here for
    # "balanced", fast enough for "quality".
    assert [f.quant for f in got.fits if f.recommended] == ["Q4_K_M"]
    assert by["Q8_0"].est_decode_tps < 8 <= by["Q4_K_M"].est_decode_tps
    with SizedHub(files, sizes).client() as client:
        slow = remote_offer(client, REPO, load_profile(LAPTOP), Preferences(speed="quality"))
    assert slow.best is not None and slow.best.quant == "Q8_0"
    assert by["Q8_0"].installed and not by["Q4_K_M"].installed
    # Only the smallest file's header was read, over a range (no download).
    files_read = {r.url.path for r in hub.requests if "/resolve/" in r.url.path}
    assert files_read == {f"/{REPO}/resolve/main/Tiny-Q4_K_M.gguf"}
    assert all("Range" in r.headers for r in hub.requests if "/resolve/" in r.url.path)


def test_a_repo_without_loadable_files_is_said():
    with FakeHub({"README.md": b"hi"}).client() as client:
        with pytest.raises(HubError, match="no GGUF"):
            remote_offer(client, REPO, load_profile(LAPTOP), Preferences())


@pytest.mark.parametrize("profile", ["laptop_rtx4060_intel_16gb", "sbc_arm_2gb", "server_2x_rtx3090_128gb"])
def test_the_catalog_is_offered_fitting_first_with_one_choice_each(profile: str):
    offers = catalog_offers(Catalog.load_default(), load_profile(profile), Preferences())
    fitting = [o.best is not None for o in offers]
    assert fitting == sorted(fitting, reverse=True)  # every model that fits comes first
    assert all(sum(f.recommended for f in o.fits) <= 1 for o in offers)
    assert all(o.best is None or o.best.fits for o in offers)


def test_the_catalog_offers_the_newest_generation():
    # A review of the store: "why Qwen3 here, not even 3.5?"
    ids = {o.model_id for o in catalog_offers(Catalog.load_default(), load_profile("laptop_cpu_only_8gb"), Preferences())}
    assert "qwen3.5-2b" in ids and "qwen3-1.7b" not in ids


def test_a_bigger_machine_fits_more():
    catalog = Catalog.load_default()
    small = sum(o.best is not None for o in catalog_offers(catalog, load_profile("sbc_arm_2gb"), Preferences()))
    big = sum(o.best is not None for o in catalog_offers(catalog, load_profile("server_2x_rtx3090_128gb"), Preferences()))
    assert small < big


@pytest.mark.parametrize("profile", ["laptop_rtx4060_intel_16gb", "laptop_cpu_only_8gb", "workstation_rtx4090_64gb"])
def test_one_model_is_recommended_and_every_fit_holds_a_working_context(profile: str):
    """Seen in the store on an RTX 4060: Qwen3 14B "recommended" with a 2K context, and
    nearly every card marked recommended."""
    prefs = Preferences()
    offers = catalog_offers(Catalog.load_default(), load_profile(profile), prefs)
    tops = [o for o in offers if o.top]
    assert len(tops) == 1 and offers[0] is tops[0]
    assert all(f.context >= prefs.min_context for o in offers for f in o.fits if f.fits)
    fast = [o.best.est_decode_tps >= 8 for o in offers[1:] if o.best is not None]
    assert fast == sorted(fast, reverse=True)  # fast enough before slower


def test_a_repo_the_catalog_knows_is_offered_under_the_catalog_id():
    # Its download is installed under the catalog's id (ModelStore.pull with the identity):
    # the offer uses the same id, or an installed quantisation would show as not installed.
    known = Catalog.load_default().get("qwen3-1.7b").model_copy(update={"gguf_repo": REPO})
    files = {"Tiny-Q4_K_M.gguf": MODEL, "Tiny-Q8_0.gguf": MODEL}
    with FakeHub(files).client() as client:
        got = remote_offer(client, REPO, load_profile(LAPTOP), Preferences(),
                           installed={("qwen3-1.7b", "Q4_K_M")}, catalog=Catalog([known]))  # fmt: skip
    assert (got.model_id, got.name) == ("qwen3-1.7b", known.name)
    assert {f.quant: f.installed for f in got.fits} == {"Q4_K_M": True, "Q8_0": False}


def test_a_speed_is_called_measured_only_when_this_machine_measured_it():
    from meitapo.calibration import Calibration
    from meitapo.engines.bench import Speeds, bench_result
    from meitapo.models.market import offer
    from meitapo.planner import assign

    catalog = Catalog.load_default()
    cpu_only = load_profile("laptop_cpu_only_8gb")
    spec = catalog.get("qwen3-1.7b")
    guessed = offer(spec, cpu_only, Preferences())
    assert guessed.best is not None and not guessed.best.measured
    a = assign(cpu_only, catalog, "qwen3-1.7b", "Q4_K_M")
    speeds = Speeds(short_context=40, short_decode_tps=20, long_context=1040, long_decode_tps=18,
                    prompt_tokens=1024, prefill_tps=200)  # fmt: skip
    calibration = Calibration(fingerprint="x").with_result(bench_result(spec, a, speeds, threads=4))
    measured = {f.quant: f.measured for f in offer(spec, cpu_only, Preferences(), calibration).fits}
    assert measured["Q4_K_M"] and not measured["Q8_0"]  # only the configuration that ran
    # With part of the machine, a speed measured with all of it is an estimate.
    shared = offer(spec, cpu_only, Preferences(share=50), calibration)
    assert not any(f.measured for f in shared.fits)


def test_a_speed_scaled_from_another_model_is_an_estimate():
    from meitapo.calibration import Calibration
    from meitapo.engines.bench import Speeds, bench_result
    from meitapo.models.market import offer
    from meitapo.planner import assign

    catalog = Catalog.load_default()
    cpu_only = load_profile("laptop_cpu_only_8gb")
    small = catalog.get("qwen3-0.6b")
    a = assign(cpu_only, catalog, "qwen3-0.6b", "Q4_K_M")
    speeds = Speeds(short_context=40, short_decode_tps=30, long_context=1040, long_decode_tps=28,
                    prompt_tokens=1024, prefill_tps=300)  # fmt: skip
    calibration = Calibration(fingerprint="x").with_result(bench_result(small, a, speeds, threads=4))
    other = offer(catalog.get("qwen3-1.7b"), cpu_only, Preferences(), calibration)
    assert other.best is not None and not other.best.measured  # the CPU pool is calibrated, not this model


def test_a_helper_model_is_not_offered_as_the_main_one():
    from meitapo.models.market import offer

    catalog = Catalog.load_default()
    guard = next(m for m in catalog if "main" not in m.roles)
    assert not offer(guard, load_profile(LAPTOP), Preferences()).main
    assert offer(catalog.get("qwen3-1.7b"), load_profile(LAPTOP), Preferences()).main
