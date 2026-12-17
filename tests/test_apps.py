"""Models LM Studio and Hugging Face's cache keep here: found, registered where they lie."""

from __future__ import annotations

from pathlib import Path

from gguf_writer import dense_model, gguf_bytes

from meitapo.catalog import Catalog
from meitapo.models.apps import HF_CACHE, LMSTUDIO, find_hf_cache, find_lmstudio, hf_cache_dir
from meitapo.models.store import ModelStore

MODEL = dense_model(layers=2)
MMPROJ = gguf_bytes({"general.architecture": "clip"}, [("v.blk.0.attn_q.weight", (64, 64))])


def _write(path: Path, data: bytes = MODEL) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_lm_studio_models_are_found_by_publisher_and_repo(tmp_path: Path):
    root = tmp_path / "models"
    model = _write(root / "lmstudio-community" / "Qwen3-8B-GGUF" / "Qwen3-8B-Q4_K_M.gguf")
    _write(root / "lmstudio-community" / "Qwen3-8B-GGUF" / "mmproj-F16.gguf", MMPROJ)  # an add-on, not a model
    first = _write(root / "unsloth" / "Big-GGUF" / "Big-Q4_K_M-00001-of-00002.gguf")
    second = _write(root / "unsloth" / "Big-GGUF" / "Big-Q4_K_M-00002-of-00002.gguf")
    _write(root / "unsloth" / "Half-GGUF" / "Half-Q4_K_M-00001-of-00002.gguf")  # still downloading
    _write(root / "loose.gguf")  # not where LM Studio puts models

    found = {f.name: f for f in find_lmstudio((root, tmp_path / "absent"))}
    assert set(found) == {"lmstudio-community/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf", "unsloth/Big-GGUF/Big-Q4_K_M-00001-of-00002.gguf"}
    qwen = found["lmstudio-community/Qwen3-8B-GGUF/Qwen3-8B-Q4_K_M.gguf"]
    assert (qwen.app, qwen.files, qwen.repo, qwen.model_id) == (LMSTUDIO, (model,), "lmstudio-community/Qwen3-8B-GGUF", "qwen3-8b")
    assert found["unsloth/Big-GGUF/Big-Q4_K_M-00001-of-00002.gguf"].files == (first, second)


def test_hugging_face_cache_models_are_found_once_per_file(tmp_path: Path):
    hub = tmp_path / "hub"
    repo = hub / "models--unsloth--Qwen3-1.7B-GGUF"
    blob = _write(repo / "blobs" / "abc123")
    for revision in ("old", "new"):  # two revisions of one file: one blob, listed once
        link = repo / "snapshots" / revision / "Qwen3-1.7B-Q4_K_M.gguf"
        link.parent.mkdir(parents=True)
        link.symlink_to(blob)
    (repo / "refs").mkdir()
    (repo / "refs" / "main").write_text("new")
    _write(hub / "models--someone--bert" / "snapshots" / "r" / "model.safetensors", b"x")  # not GGUF

    found = find_hf_cache(hub)
    assert [(f.app, f.name, f.repo) for f in found] == [
        (HF_CACHE, "unsloth/Qwen3-1.7B-GGUF/Qwen3-1.7B-Q4_K_M.gguf", "unsloth/Qwen3-1.7B-GGUF")
    ]
    assert "new" in str(found[0].files[0])  # the revision `main` names
    assert find_hf_cache(tmp_path / "no-cache") == ()


def test_the_hugging_face_cache_is_where_its_variables_say(tmp_path: Path):
    home = tmp_path
    assert hf_cache_dir({}, home) == home / ".cache" / "huggingface" / "hub"
    assert hf_cache_dir({"XDG_CACHE_HOME": "/x"}, home) == Path("/x/huggingface/hub")
    assert hf_cache_dir({"HF_HOME": "/h", "XDG_CACHE_HOME": "/x"}, home) == Path("/h/hub")
    assert hf_cache_dir({"HF_HUB_CACHE": "/c", "HF_HOME": "/h"}, home) == Path("/c")


def test_found_models_are_registered_where_they_lie_and_forgotten_when_gone(tmp_path: Path):
    root = tmp_path / "lmstudio"
    known = _write(root / "unsloth" / "Qwen3-1.7B-GGUF" / "Qwen3-1.7B-Q4_K_M.gguf")  # a catalog repo
    own = _write(root / "someone" / "Tiny-GGUF" / "Tiny-Q8_0.gguf")
    vision = _write(root / "someone" / "Eyes-GGUF" / "Eyes-Q4_K_M.gguf", gguf_bytes(
        {"general.architecture": "llama"}, [("v.patch_embd.weight", (16, 16))]
    ))  # fmt: skip
    store = ModelStore(tmp_path / "store")
    added, skipped = store.sync_found(LMSTUDIO, find_lmstudio((root,)), Catalog.load_default())

    by_id = {m.id: m for m in added}
    assert set(by_id) == {"qwen3-1.7b", "tiny"}
    qwen = by_id["qwen3-1.7b"]  # the catalog's id and name: it merges with the catalog entry
    assert (qwen.spec.name, qwen.quant, qwen.files, qwen.managed) == ("Qwen3 1.7B", "Q4_K_M", (known,), False)
    assert qwen.source == "lmstudio:unsloth/Qwen3-1.7B-GGUF/Qwen3-1.7B-Q4_K_M.gguf"
    assert by_id["tiny"].files == (own,) and by_id["tiny"].spec.gguf_repo == "someone/Tiny-GGUF"
    assert [(s.app, s.reason, s.name) for s in skipped] == [(LMSTUDIO, "vision_in_file", "someone/Eyes-GGUF/Eyes-Q4_K_M.gguf")]
    assert vision.exists()

    again, _ = store.sync_found(LMSTUDIO, find_lmstudio((root,)), Catalog.load_default())
    assert again == []  # already registered
    own.unlink()  # deleted in LM Studio
    store.sync_found(LMSTUDIO, find_lmstudio((root,)), Catalog.load_default())
    assert {m.id for m in store.list()} == {"qwen3-1.7b"}
    assert known.exists()  # never touched
