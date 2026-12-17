from __future__ import annotations

import hashlib
from pathlib import Path

import httpx
import pytest
from conftest import load_profile
from gguf_writer import dense_model, gguf_bytes

from meitapo.catalog import Catalog
from meitapo.catalog.spec import ModelSpec
from meitapo.models.gguf import GgufError
from meitapo.download import DownloadError, RemoteFile, download_file
from meitapo.models.hub import HubError, find_quant, list_quants, remote_spec
from meitapo.models.store import ModelStore, NotAModel, with_installed
from meitapo.planner import assign, plan

REPO = "org/Tiny-GGUF"


class FakeHub:
    """Serves the HF model API and files, honouring Range requests."""

    def __init__(self, files: dict[str, bytes], *, honour_range: bool = True) -> None:
        self.files = files
        self.honour_range = honour_range
        self.requests: list[httpx.Request] = []

    def siblings(self) -> list[dict]:
        return [
            {"rfilename": name, "size": len(data), "lfs": {"sha256": hashlib.sha256(data).hexdigest()}}
            for name, data in self.files.items()
        ]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path == f"/api/models/{REPO}":
            return httpx.Response(200, json={"siblings": self.siblings()})
        if path.startswith("/api/models/"):
            return httpx.Response(404)
        name = path.removeprefix(f"/{REPO}/resolve/main/")
        data = self.files.get(name)
        if data is None:
            return httpx.Response(404)
        range_header = request.headers.get("Range")
        if range_header and self.honour_range:
            start, _, end = range_header.removeprefix("bytes=").partition("-")
            stop = int(end) + 1 if end else len(data)
            return httpx.Response(206, content=data[int(start) : stop])
        return httpx.Response(200, content=data)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


MODEL = dense_model(layers=4)
FILES = {
    "Tiny-Q4_K_M.gguf": MODEL,
    "Tiny-Q8_0.gguf": MODEL + b"\0" * 100,
    "Big-Q4_K_M-00001-of-00002.gguf": MODEL,
    "Big-Q4_K_M-00002-of-00002.gguf": gguf_bytes({}, [("blk.3.ffn_gate.weight", (64, 64))]),
    "Broken-Q6_K-00001-of-00003.gguf": MODEL,  # parts 2 and 3 missing
    "mmproj-Tiny-F16.gguf": MODEL,
    "eagle3-Tiny-Q8_0.gguf": MODEL,
    "README.md": b"hi",
    "UD/Tiny-UD-Q5_K_XL.gguf": MODEL,
}


# --- hub ----------------------------------------------------------------------


def test_list_quants_groups_files_and_skips_noise():
    with FakeHub(FILES).client() as client:
        quants = list_quants(client, REPO)
    found = {(q.model_id, q.quant): len(q.files) for q in quants}
    assert found == {
        ("tiny", "Q4_K_M"): 1,
        ("tiny", "Q8_0"): 1,  # eagle3 draft not mixed in
        ("big", "Q4_K_M"): 2,
        ("tiny", "UD-Q5_K_XL"): 1,
    }
    assert [q.size for q in quants] == sorted(q.size for q in quants)


def test_unknown_repo_is_a_hub_error():
    with FakeHub(FILES).client() as client, pytest.raises(HubError):
        list_quants(client, "org/missing")


def test_find_quant_prefers_exact_then_ud_and_the_base_model():
    with FakeHub(FILES).client() as client:
        quants = list_quants(client, REPO)
    assert find_quant(quants, "q4_k_m").model_id == "tiny"  # shorter name wins over "big"
    assert find_quant(quants, "Q5_K_XL").quant == "UD-Q5_K_XL"
    assert find_quant(quants, "Q2_K") is None


def test_remote_spec_reads_headers_over_ranges():
    hub = FakeHub(FILES)
    with hub.client() as client:
        remote = find_quant(list_quants(client, REPO), "Q4_K_M")
        spec = remote_spec(client, remote)
    assert spec.layers == 4
    assert spec.gguf_repo == REPO
    assert any("Range" in r.headers for r in hub.requests)


# --- downloads ----------------------------------------------------------------


def _remote(name: str, data: bytes) -> RemoteFile:
    return RemoteFile(path=name, size=len(data), sha256=hashlib.sha256(data).hexdigest())


def test_download_verifies_and_reports_progress(tmp_path: Path):
    seen = []
    with FakeHub(FILES).client() as client:
        dest = tmp_path / "m.gguf"
        url = f"https://huggingface.co/{REPO}/resolve/main/Tiny-Q4_K_M.gguf"
        download_file(client, url, dest, _remote("Tiny-Q4_K_M.gguf", MODEL), lambda d, t: seen.append((d, t)))
    assert dest.read_bytes() == MODEL
    assert seen[-1] == (len(MODEL), len(MODEL))
    assert not (tmp_path / "m.gguf.part").exists()


@pytest.mark.parametrize("honour_range", [True, False])
def test_download_resumes_or_restarts(tmp_path: Path, honour_range: bool):
    dest = tmp_path / "m.gguf"
    (tmp_path / "m.gguf.part").write_bytes(MODEL[:1000])
    hub = FakeHub(FILES, honour_range=honour_range)
    with hub.client() as client:
        url = f"https://huggingface.co/{REPO}/resolve/main/Tiny-Q4_K_M.gguf"
        download_file(client, url, dest, _remote("Tiny-Q4_K_M.gguf", MODEL))
    assert dest.read_bytes() == MODEL
    assert hub.requests[-1].headers["Range"] == "bytes=1000-"


def test_checksum_mismatch_deletes_the_partial_file(tmp_path: Path):
    bad = RemoteFile(path="Tiny-Q4_K_M.gguf", size=len(MODEL), sha256="0" * 64)
    with FakeHub(FILES).client() as client, pytest.raises(DownloadError, match="checksum"):
        url = f"https://huggingface.co/{REPO}/resolve/main/Tiny-Q4_K_M.gguf"
        download_file(client, url, tmp_path / "m.gguf", bad)
    assert not (tmp_path / "m.gguf.part").exists()
    assert not (tmp_path / "m.gguf").exists()


# --- store ----------------------------------------------------------------------


def test_pull_installs_and_remove_deletes(tmp_path: Path):
    store = ModelStore(tmp_path)
    identity = ModelSpec(
        id="tiny-model", name="Tiny Model", family="tiny", roles=("guard",),
        params_b=1, layers=1, kv_heads=1, head_dim=1, context_max=1,
    )  # fmt: skip
    with FakeHub(FILES).client() as client:
        remote = find_quant(list_quants(client, REPO), "Q4_K_M")
        installed = store.pull(client, remote, identity=identity)

    assert installed.path == tmp_path / "org--Tiny-GGUF" / "Tiny-Q4_K_M.gguf"
    assert installed.spec.layers == 4  # architecture from the real header
    assert (installed.id, installed.spec.name, installed.spec.roles) == ("tiny-model", "Tiny Model", ("guard",))
    assert ModelStore(tmp_path).find("tiny-model", "q4_k_m") == installed  # persisted

    store.remove("tiny-model")
    assert not installed.path.exists()
    assert store.list() == []


def test_pull_split_model_downloads_every_part(tmp_path: Path):
    store = ModelStore(tmp_path)
    with FakeHub(FILES).client() as client:
        remote = next(q for q in list_quants(client, REPO) if q.model_id == "big")
        installed = store.pull(client, remote)
    assert len(installed.files) == 2 and all(f.exists() for f in installed.files)


def test_import_registers_without_copying_and_rm_keeps_the_file(tmp_path: Path):
    source = tmp_path / "outside" / "My-Model-IQ4_XS.gguf"
    source.parent.mkdir()
    source.write_bytes(MODEL)
    store = ModelStore(tmp_path / "store")

    installed = store.import_file(source)
    assert (installed.id, installed.quant, installed.files) == ("my-model", "IQ4_XS", (source,))
    assert installed.spec.file_size_gb == {"IQ4_XS": len(MODEL) / 1e9}

    store.remove("my-model")
    assert source.exists()


def test_an_earlier_install_reads_its_embedding_and_output_once(tmp_path: Path):
    """Installed before they were read from the header: the plan could not place them
    (llama.cpp keeps the embedding in RAM), so the file is read again, once."""
    import json

    source = tmp_path / "My-Model-IQ4_XS.gguf"
    source.write_bytes(MODEL)
    store = ModelStore(tmp_path / "store")
    placed = store.import_file(source).spec
    assert placed.embedding_size_gb["IQ4_XS"] > 0
    registry = json.loads(store.registry_path.read_text())
    for model in registry["models"]:
        model["spec"].pop("embedding_size_gb"), model["spec"].pop("output_size_gb")
    store.registry_path.write_text(json.dumps(registry))
    assert store.list()[0].spec.embedding_size_gb == placed.embedding_size_gb
    assert "embedding_size_gb" in json.loads(store.registry_path.read_text())["models"][0]["spec"]  # kept
    source.write_bytes(b"not a model any more")  # not read again
    assert store.list()[0].spec.embedding_size_gb == placed.embedding_size_gb


def test_import_rejects_missing_parts_and_non_gguf(tmp_path: Path):
    store = ModelStore(tmp_path)
    split = tmp_path / "X-Q4_K_M-00001-of-00002.gguf"
    split.write_bytes(MODEL)
    with pytest.raises(FileNotFoundError, match="missing parts"):
        store.import_file(split)
    junk = tmp_path / "junk.gguf"
    junk.write_bytes(b"not a model at all")
    with pytest.raises(GgufError):
        store.import_file(junk)


def test_import_refuses_an_image_add_on_and_reads_the_quant_from_the_header(tmp_path: Path):
    store = ModelStore(tmp_path)
    mmproj = tmp_path / "mmproj-F16.gguf"  # LM Studio keeps these beside the model
    mmproj.write_bytes(gguf_bytes({"general.architecture": "clip"}, [("v.blk.0.attn_q.weight", (64, 64))]))
    with pytest.raises(NotAModel, match="mmproj"):
        store.import_file(mmproj)
    merged = tmp_path / "with-vision.gguf"  # Ollama's own format: the encoder inside
    merged.write_bytes(gguf_bytes({"general.architecture": "llama"}, [("v.patch_embd.weight", (16, 16))]))
    with pytest.raises(NotAModel, match="vision encoder"):
        store.import_file(merged)
    plain = tmp_path / "my-model.gguf"  # no quant in the name: the header's file type says it
    plain.write_bytes(dense_model(layers=2, **{"general.file_type": 15}))
    assert store.import_file(plain).quant == "Q4_K_M"
    assert store.list() and all(m.files[0] == plain for m in store.list())


def test_installed_models_join_the_catalog_and_the_plan(tmp_path: Path, catalog: Catalog):
    store = ModelStore(tmp_path)
    path = tmp_path / "Tiny-Q4_K_M.gguf"
    path.write_bytes(MODEL)
    store.import_file(path)  # not in the catalog
    qwen = tmp_path / "Qwen3-4B-Q5_K_M.gguf"
    qwen.write_bytes(dense_model(layers=36))
    store.import_file(qwen, model_id="qwen3-4b")  # a catalog model

    merged = with_installed(catalog, store.list())
    assert merged.get("tiny").quants == ("Q4_K_M",)
    qwen_spec = merged.get("qwen3-4b")
    assert qwen_spec.name == "Qwen3 4B"  # identity from the catalog
    assert qwen_spec.file_size_gb["Q5_K_M"] == pytest.approx(len(dense_model(layers=36)) / 1e9)
    assert set(qwen_spec.quants) >= {"Q4_K_M", "Q5_K_M", "Q8_0"}

    # The tiny imported model is now a planning option (main role by default).
    result = plan(load_profile("laptop_i7_mx150_nouveau"), merged)
    assert result.main.model_id in {m.id for m in merged}


def test_a_superseded_model_is_not_recommended_but_stays_usable(tmp_path: Path, catalog: Catalog):
    # The store recommended Qwen3 after Qwen3.5 came out: a newer generation replaces
    # the old one in what is recommended, but a model the user has stays usable.
    assert catalog.get("qwen3-4b").superseded_by == "qwen3.5-4b"
    assert "qwen3-4b" not in {m.id for m in catalog.for_role("main")}
    assert "qwen3.5-4b" in {m.id for m in catalog.for_role("main")}

    store = ModelStore(tmp_path)
    qwen = tmp_path / "Qwen3-4B-Q5_K_M.gguf"
    qwen.write_bytes(dense_model(layers=36))
    store.import_file(qwen, model_id="qwen3-4b")
    merged = with_installed(catalog, store.list())
    assert "qwen3-4b" not in {m.id for m in merged.for_role("main")}
    profile = load_profile("laptop_cpu_only_8gb")
    assert assign(profile, merged, "qwen3-4b", "Q5_K_M").model_id == "qwen3-4b"  # chosen by the user, it runs

    # Without its successor (a catalog of its own) it is offered as before.
    assert Catalog([catalog.get("qwen3-4b")]).for_role("main")


def test_every_successor_is_in_the_catalog(catalog: Catalog):
    ids = {m.id for m in catalog}
    assert all(m.superseded_by in ids for m in catalog if m.superseded_by)
