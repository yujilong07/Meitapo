"""The user's Ollama models: found, registered where they lie, planned like any other."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from gguf_writer import dense_model, gguf_bytes

from meitapo.catalog import Catalog
from meitapo.catalog.spec import Sampling
from meitapo.models.ollama import display_name, find_models, model_dirs, parse_manifest, sampling_from_params
from meitapo.models.store import ModelStore, with_installed

Q4_K_M = 15  # llama.cpp's general.file_type


class FakeOllama:
    """An Ollama models directory: manifests and content-addressed blobs."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def blob(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        path = self.root / "blobs" / f"sha256-{digest}"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return f"sha256:{digest}"

    def add(self, name: str, model: bytes, params: dict | None = None, registry: str = "registry.ollama.ai") -> Path:
        repo, tag = name.split(":")
        path = repo if "/" in repo else f"library/{repo}"
        layers = [{"mediaType": "application/vnd.ollama.image.model", "digest": self.blob(model), "size": len(model)}]
        if params is not None:
            data = json.dumps(params).encode()
            layers.append({"mediaType": "application/vnd.ollama.image.params", "digest": self.blob(data)})
        manifest = self.root / "manifests" / registry / path / tag
        manifest.parent.mkdir(parents=True, exist_ok=True)
        manifest.write_text(json.dumps({"schemaVersion": 2, "layers": layers}))
        return self.root / "blobs" / f"sha256-{layers[0]['digest'].split(':')[1]}"


def _model(**extra) -> bytes:
    return dense_model(**{"general.file_type": Q4_K_M, **extra})


# --- finding them ---------------------------------------------------------------------


def test_models_are_found_with_the_name_ollama_shows(tmp_path: Path):
    ollama = FakeOllama(tmp_path)
    blob = ollama.add("gemma4:12b-it-qat", _model(), params={"temperature": 1, "top_k": 64, "top_p": 0.95})
    [found] = find_models((tmp_path,))
    assert found.name == "gemma4:12b-it-qat" and found.model_id == "gemma4-12b-it-qat"
    assert found.blob == blob and found.source == "ollama:gemma4:12b-it-qat"
    assert found.sampling == Sampling(temperature=1, top_k=64, top_p=0.95)


def test_names_outside_the_library_keep_their_namespace():
    assert display_name(("registry.ollama.ai", "library", "qwen3", "1.7b")) == "qwen3:1.7b"
    assert display_name(("registry.ollama.ai", "someone", "tuned", "latest")) == "someone/tuned:latest"
    assert display_name(("hf.co", "unsloth", "Qwen3-4B-GGUF", "Q4_K_M")) == "hf.co/unsloth/Qwen3-4B-GGUF:Q4_K_M"


def test_one_file_under_two_names_is_one_model(tmp_path: Path):
    ollama = FakeOllama(tmp_path)
    ollama.add("qwen3:latest", _model())
    ollama.add("qwen3:8b", _model())
    assert len(find_models((tmp_path,))) == 1


def test_what_cannot_be_read_is_not_found_and_never_an_error(tmp_path: Path):
    ollama = FakeOllama(tmp_path)
    missing = ollama.add("gone:1b", _model(layers=2))
    missing.unlink()  # a half-deleted model
    (tmp_path / "manifests" / "registry.ollama.ai" / "library" / "broken").mkdir(parents=True)
    (tmp_path / "manifests" / "registry.ollama.ai" / "library" / "broken" / "x").write_text("not json")
    assert find_models((tmp_path,)) == ()
    assert find_models((tmp_path / "nowhere",)) == ()
    assert parse_manifest('{"layers": "nonsense"}') == (None, None)


def test_ollama_models_dir_setting_is_looked_at_first(tmp_path: Path):
    dirs = model_dirs({"OLLAMA_MODELS": str(tmp_path / "big-disk")}, home=tmp_path)
    assert dirs[:2] == (tmp_path / "big-disk", tmp_path / ".ollama" / "models")


def test_ollama_params_give_the_sampling_settings():
    assert sampling_from_params({"temperature": 0.6, "top_k": 20, "stop": ["<|im_end|>"]}) == Sampling(
        temperature=0.6, top_k=20
    )
    assert sampling_from_params({"stop": ["x"]}) is None
    assert sampling_from_params({"temperature": -1}) is None  # nonsense: no recommendation


# --- registering them -------------------------------------------------------------------


def test_a_model_is_registered_where_it_lies(tmp_path: Path):
    ollama = FakeOllama(tmp_path / "ollama")
    blob = ollama.add("gemma4:12b-it-qat", _model(), params={"temperature": 1.0})
    store = ModelStore(tmp_path / "models")
    added, skipped = store.sync_ollama(find_models((tmp_path / "ollama",)))
    [model] = added
    assert skipped == []
    assert model.files == (blob,) and not model.managed  # no copy, never deleted by Meitapo
    assert model.quant == "Q4_K_M"  # from the header: the blob's name says nothing
    assert model.spec.name == "gemma4:12b-it-qat" and model.spec.family == "gemma"
    assert model.spec.sampling == Sampling(temperature=1.0) and model.spec.sampling_from == "ollama"
    assert store.sync_ollama(find_models((tmp_path / "ollama",))) == ([], [])  # once
    store.remove(model.id)
    assert blob.exists()


def test_the_files_own_settings_win_over_ollamas(tmp_path: Path):
    ollama = FakeOllama(tmp_path / "ollama")
    ollama.add("m:1b", _model(**{"general.sampling.temp": 0.7}), params={"temperature": 1.0})
    [model], _ = ModelStore(tmp_path / "models").sync_ollama(find_models((tmp_path / "ollama",)))
    assert model.spec.sampling.temperature == pytest.approx(0.7) and model.spec.sampling_from == "gguf"


def test_a_model_removed_from_ollama_is_forgotten(tmp_path: Path):
    ollama = FakeOllama(tmp_path / "ollama")
    blob = ollama.add("m:1b", _model())
    store = ModelStore(tmp_path / "models")
    store.sync_ollama(find_models((tmp_path / "ollama",)))
    blob.unlink()  # `ollama rm`
    store.sync_ollama(find_models((tmp_path / "ollama",)))
    assert store.list() == []


def test_a_file_already_imported_is_not_registered_twice(tmp_path: Path):
    ollama = FakeOllama(tmp_path / "ollama")
    blob = ollama.add("m:1b", _model())
    store = ModelStore(tmp_path / "models")
    store.import_file(blob)
    assert store.sync_ollama(find_models((tmp_path / "ollama",))) == ([], [])
    assert len(store.list()) == 1


def test_a_file_llama_cpp_cannot_load_is_skipped_and_says_why(tmp_path: Path):
    # Ollama's own engine runs vision models from one file; llama.cpp needs the encoder apart.
    merged = gguf_bytes(
        {"general.architecture": "llama", "llama.block_count": 1, "llama.attention.head_count": 2,
         "llama.context_length": 4096, "llama.embedding_length": 8, "general.file_type": Q4_K_M},
        [("token_embd.weight", (8, 10)), ("blk.0.attn_k.weight", (8, 8)), ("v.blk.0.attn_k.weight", (8, 8))],
    )  # fmt: skip
    ollama = FakeOllama(tmp_path / "ollama")
    ollama.add("vision:4b", merged)
    ollama.add("junk:1b", b"not a gguf file at all")
    added, skipped = ModelStore(tmp_path / "models").sync_ollama(find_models((tmp_path / "ollama",)))
    assert added == []
    assert sorted((s.name, s.reason) for s in skipped) == [("junk:1b", "unreadable"), ("vision:4b", "vision_in_file")]


def test_an_ollama_model_is_planned_like_any_other(tmp_path: Path):
    ollama = FakeOllama(tmp_path / "ollama")
    ollama.add("m:1b", _model())
    store = ModelStore(tmp_path / "models")
    store.sync_ollama(find_models((tmp_path / "ollama",)))
    catalog = with_installed(Catalog.load_default(), store.list())
    assert catalog.get("m-1b").quants == ("Q4_K_M",)
