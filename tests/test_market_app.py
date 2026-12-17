"""The model store in the app: downloads beside a running model, cancel, remove, the API."""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from gguf_writer import dense_model
from test_app import ORIGIN, RecordingBus, _app, _deps

from meitapo.app.market import ModelMarket
from meitapo.app.runtime import ModelRuntime, Phase
from meitapo.app.server import TOKEN_HEADER
from meitapo.errors import Refusal

REPO, NAME = "someone/Small-Coder-GGUF", "Small-Coder-Q4_K_M.gguf"
DATA = dense_model(layers=6)


def hub(gate: threading.Event | None = None):
    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/api/models/{REPO}":
            sibling = {"rfilename": NAME, "size": len(DATA), "lfs": {"sha256": hashlib.sha256(DATA).hexdigest()}}
            return httpx.Response(200, json={"siblings": [sibling]})
        if request.url.path == f"/{REPO}/resolve/main/{NAME}":
            if gate is not None and request.headers.get("Range") is None:
                gate.wait(5)  # the whole file: held until the test lets it go
            content = DATA
            if (wanted := request.headers.get("Range")) is not None:
                start, _, end = wanted.removeprefix("bytes=").partition("-")
                content = DATA[int(start) : int(end) + 1 if end else None]
                return httpx.Response(206, content=content)
            return httpx.Response(200, content=content)
        if request.url.path == "/api/models":
            return httpx.Response(200, json=[{"id": REPO, "downloads": 5, "tags": ["license:mit"]}])
        return httpx.Response(404)

    return answer


def _running(tmp_path: Path, handler) -> tuple[ModelRuntime, ModelMarket, RecordingBus]:
    deps, _ = _deps(tmp_path)
    deps.http_client = lambda: httpx.Client(transport=httpx.MockTransport(handler))
    bus = RecordingBus()
    runtime = ModelRuntime(bus, deps)
    runtime.choose("tiny", "Q4_K_M")
    assert runtime.wait_idle(10) and runtime.state.phase is Phase.READY, runtime.state.error
    return runtime, ModelMarket(runtime, bus), bus


def _finished(market: ModelMarket, timeout: float = 10) -> dict:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        downloads = market.view()["downloads"]
        if downloads and downloads[-1]["status"] != "running":
            return downloads[-1]
        time.sleep(0.02)
    raise AssertionError("the download did not finish")


def test_a_model_downloads_while_the_running_one_keeps_working(tmp_path: Path):
    runtime, market, bus = _running(tmp_path, hub())
    server = runtime.base_url
    market.download(REPO, "Q4_K_M")
    done = _finished(market)
    assert done["status"] == "done" and done["model_id"] == "small-coder" and done["done"] == len(DATA)
    assert runtime.deps.store.find("small-coder", "Q4_K_M") is not None
    assert runtime.state.phase is Phase.READY and runtime.base_url == server  # never stopped
    assert any(c.id == "small-coder" and c.installed for c in runtime.state.choices)  # ready to choose
    assert any(e["type"] == "market" for e in bus.events)
    runtime.stop()


def test_a_cancelled_download_leaves_nothing(tmp_path: Path):
    gate = threading.Event()
    runtime, market, _ = _running(tmp_path, hub(gate))
    started = market.download(REPO, "Q4_K_M")
    with pytest.raises(Refusal) as twice:
        market.download(REPO, "Q4_K_M")
    assert twice.value.code == "market.busy"
    market.cancel(started.id)
    gate.set()
    assert _finished(market)["status"] == "cancelled"
    assert runtime.deps.store.find("small-coder", "Q4_K_M") is None
    assert not (runtime.deps.store.root / REPO.replace("/", "--")).exists()
    runtime.stop()


def test_the_running_model_is_not_removed(tmp_path: Path):
    runtime, market, _ = _running(tmp_path, hub())
    with pytest.raises(Refusal) as refused:
        market.remove("tiny", "Q4_K_M")
    assert refused.value.code == "market.in_use" and runtime.deps.store.find("tiny", "Q4_K_M")
    market.download(REPO, "Q4_K_M")
    _finished(market)
    market.remove("small-coder", "Q4_K_M")
    assert runtime.deps.store.find("small-coder", "Q4_K_M") is None
    assert not any(c.id == "small-coder" for c in runtime.state.choices)
    runtime.stop()


def test_installed_and_recommended_models_are_judged_here(tmp_path: Path):
    runtime, market, _ = _running(tmp_path, hub())
    installed = market.installed()
    tiny = next(o for o in installed if o["model_id"] == "tiny")
    assert tiny["in_use"] and tiny["fits"][0]["fits"] and not tiny["managed"]  # imported: files stay
    assert market.recommended() and all(o["source"] == "catalog" for o in market.recommended())
    runtime.stop()


def test_the_store_over_the_api(tmp_path: Path):
    app, ctx = _app(tmp_path)
    ctx.runtime.deps.http_client = lambda: httpx.Client(transport=httpx.MockTransport(hub()))
    ctx.market = ModelMarket(ctx.runtime, ctx.bus)
    ctx.runtime.choose("tiny", "Q4_K_M")
    assert ctx.runtime.wait_idle(10)
    key = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get("/api/market/search", params={"q": "coder"}).status_code == 403  # the token
        found = client.get("/api/market/search", params={"q": "coder"}, headers=key).json()["results"]
        assert found[0]["repo"] == REPO and found[0]["license"] == "mit"
        offer = client.get("/api/market/offer", params={"repo": REPO}, headers=key).json()["offer"]
        assert offer["model_id"] == "small-coder" and offer["fits"][0]["recommended"]
        bad = client.get("/api/market/offer", params={"repo": "../../etc"}, headers=key)
        assert (bad.status_code, bad.json()["code"]) == (400, "market.bad_repo")
        gone = client.get("/api/market/offer", params={"repo": "nobody/Nothing-GGUF"}, headers=key)
        assert (gone.status_code, gone.json()["code"]) == (404, "market.not_found")
        started = client.post("/api/market/downloads", json={"repo": REPO, "quant": "Q4_K_M"}, headers=key)
        assert started.status_code == 200
        _finished(ctx.market)
        state = client.get("/api/state", headers=key).json()
        assert state["market"]["downloads"][-1]["status"] == "done"
        in_use = client.post("/api/market/remove", json={"id": "tiny", "quant": "Q4_K_M"}, headers=key)
        assert (in_use.status_code, in_use.json()["code"]) == (409, "market.in_use")
    ctx.runtime.stop()


def test_a_gguf_file_the_user_has_is_added_from_the_store(tmp_path: Path):
    """The window's dialog (or a typed path without a window) -> the file is registered where
    it lies and judged for this machine; what cannot be a model is refused with a reason."""
    app, ctx = _app(tmp_path)
    ctx.market = ModelMarket(ctx.runtime, ctx.bus)
    ctx.runtime.choose("tiny", "Q4_K_M")
    assert ctx.runtime.wait_idle(10)
    mine = tmp_path / "downloads" / "Home-Coder-Q5_K_M.gguf"
    mine.parent.mkdir()
    mine.write_bytes(dense_model(layers=4))
    ctx.pick_model = lambda: str(mine)
    key = {TOKEN_HEADER: "secret"}
    with TestClient(app, base_url=ORIGIN) as client:
        chosen = client.post("/api/pick-model", headers=key).json()["path"]
        offer = client.post("/api/market/import", json={"path": chosen}, headers=key).json()["offer"]
        assert (offer["model_id"], offer["source"], offer["fits"][0]["quant"]) == ("home-coder", "local", "Q5_K_M")
        assert offer["fits"][0]["installed"] and mine.exists()  # registered where it lies
        listed = client.get("/api/market/installed", headers=key).json()["offers"]
        assert any(o["model_id"] == "home-coder" for o in listed)
        assert any(c.id == "home-coder" for c in ctx.runtime.state.choices)  # ready to choose

        def refused(path: str) -> tuple[int, str]:
            answer = client.post("/api/market/import", json={"path": path}, headers=key)
            return answer.status_code, answer.json()["code"]

        assert refused(str(tmp_path / "nothing.gguf")) == (404, "market.import_missing")
        (tmp_path / "notes.txt").write_text("hi")
        assert refused(str(tmp_path / "notes.txt")) == (400, "market.import_not_gguf")
        (tmp_path / "broken.gguf").write_bytes(b"GGUF but not really")
        assert refused(str(tmp_path / "broken.gguf")) == (400, "market.import_unreadable")
        ctx.pick_model = None  # a browser tab: no dialog, the path is typed instead
        assert client.post("/api/pick-model", headers=key).status_code == 404
    ctx.runtime.stop()


def test_hugging_face_out_of_reach_is_said(tmp_path: Path):
    def offline(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no network")

    runtime, market, _ = _running(tmp_path, hub())
    runtime.deps.http_client = lambda: httpx.Client(transport=httpx.MockTransport(offline))
    with pytest.raises(Refusal) as refused:
        market.search("qwen")
    assert refused.value.code == "market.offline"
    market.download(REPO, "Q4_K_M")
    failed = _finished(market)
    assert (failed["status"], failed["error_code"]) == ("failed", "market.offline")
    runtime.stop()


def test_a_full_disk_is_said_as_a_full_disk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runtime, market, _ = _running(tmp_path, hub())
    monkeypatch.setattr("meitapo.models.store.DISK_MARGIN_BYTES", 10**18)
    market.download(REPO, "Q4_K_M")
    failed = _finished(market)
    assert (failed["status"], failed["error_code"]) == ("failed", "market.disk")
    runtime.stop()


def test_a_cancelled_split_download_leaves_no_finished_part(tmp_path: Path):
    parts = {"Big-Q4_K_M-00001-of-00002.gguf": b"one" * 1000, "Big-Q4_K_M-00002-of-00002.gguf": b"two" * 1000}
    gate = threading.Event()
    asked = threading.Event()

    def split_hub(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"/api/models/{REPO}":
            siblings = [{"rfilename": n, "size": len(d), "lfs": {"sha256": hashlib.sha256(d).hexdigest()}}
                        for n, d in parts.items()]  # fmt: skip
            return httpx.Response(200, json={"siblings": siblings})
        name = request.url.path.removeprefix(f"/{REPO}/resolve/main/")
        if name.endswith("00002-of-00002.gguf"):
            asked.set()
            gate.wait(5)  # part 2 is held until the download was cancelled
        return httpx.Response(200, content=parts[name]) if name in parts else httpx.Response(404)

    runtime, market, _ = _running(tmp_path, split_hub)
    started = market.download(REPO, "Q4_K_M")
    assert asked.wait(5)  # part 1 is on the disk now
    folder = runtime.deps.store.root / REPO.replace("/", "--")
    assert (folder / "Big-Q4_K_M-00001-of-00002.gguf").is_file()
    market.cancel(started.id)
    gate.set()
    assert _finished(market)["status"] == "cancelled"
    deadline = time.monotonic() + 5
    while folder.exists() and time.monotonic() < deadline:  # cleaned after the status is published
        time.sleep(0.02)
    assert not folder.exists()
    runtime.stop()


def test_a_model_being_started_is_not_removed(tmp_path: Path):
    from meitapo.app.runtime import ModelRef

    runtime, market, _ = _running(tmp_path, hub())
    market.download(REPO, "Q4_K_M")
    _finished(market)
    # The user chose it: the runtime downloads or loads it now (its worker holds the files).
    # While a worker runs, nothing is removed: which files it opens is decided as it goes.
    with runtime._busy:
        runtime._target = ModelRef(id="small-coder", quant="Q4_K_M")
        for model_id in ("small-coder", "tiny"):
            with pytest.raises(Refusal) as refused:
                market.remove(model_id, "Q4_K_M")
            assert refused.value.code == "market.preparing"
        assert next(o for o in market.installed() if o["model_id"] == "small-coder")["in_use"]
    with pytest.raises(Refusal) as running:
        market.remove("tiny", "Q4_K_M")
    assert running.value.code == "market.in_use"
    # A removal holds workers off: a model chosen meanwhile waits for it.
    with runtime.idle():
        with pytest.raises(Refusal) as busy:
            runtime.choose("tiny", "Q4_K_M")
        assert busy.value.code == "model.busy"
    market.remove("small-coder", "Q4_K_M")  # started and gone: it may go
    assert runtime.deps.store.find("small-coder", "Q4_K_M") is None
    runtime.stop()


def test_ollama_models_are_removed_in_ollama_and_helpers_are_not_offered_as_main(tmp_path: Path):
    runtime, market, _ = _running(tmp_path, hub())
    store = runtime.deps.store
    tiny = store.find("tiny", "Q4_K_M")
    assert tiny is not None
    ollama = tiny.model_copy(update={"spec": tiny.spec.model_copy(update={"id": "from-ollama"}),
                                     "source": "ollama:from-ollama:latest", "managed": False})  # fmt: skip
    guard = tiny.model_copy(update={"spec": tiny.spec.model_copy(update={"id": "a-guard", "roles": ("guard",)})})
    store._add(ollama)
    store._add(guard)
    with pytest.raises(Refusal) as refused:
        market.remove("from-ollama", "Q4_K_M")  # unlisted, Ollama's sync would list it again
    assert refused.value.code == "market.ollama" and refused.value.params["name"] == "from-ollama:latest"
    assert store.find("from-ollama", "Q4_K_M") is not None
    main = {o["model_id"]: o["main"] for o in market.installed()}  # "Use" is offered for these
    assert main["tiny"] and main["from-ollama"] and not main["a-guard"]
    runtime.stop()


def test_lm_studio_and_hugging_face_cache_models_are_offered_and_removed_there(tmp_path: Path):
    from meitapo.models.apps import find_hf_cache, find_lmstudio

    studio = tmp_path / "lmstudio"
    model = studio / "someone" / "Home-Coder-GGUF" / "Home-Coder-Q5_K_M.gguf"
    model.parent.mkdir(parents=True)
    model.write_bytes(dense_model(layers=4))
    deps, _ = _deps(tmp_path)
    deps.find_apps = lambda: (*find_lmstudio((studio,)), *find_hf_cache(tmp_path / "hub"))
    bus = RecordingBus()
    runtime = ModelRuntime(bus, deps)
    runtime.start()
    assert runtime.wait_idle(10)
    choice = next(c for c in runtime.state.choices if c.id == "home-coder")
    assert choice.installed and choice.source == "lmstudio"  # shown "from LM Studio"
    market = ModelMarket(runtime, bus)
    with pytest.raises(Refusal) as refused:
        market.remove("home-coder", "Q5_K_M")  # unlisted, the next start would find it again
    assert refused.value.code == "market.other_app" and refused.value.params["app"] == "lmstudio"
    assert model.exists()
    runtime.stop()


def test_a_download_waiting_for_the_same_file_can_be_cancelled(tmp_path: Path):
    from meitapo.models.hub import find_quant, list_quants
    from meitapo.models.store import _pulling

    runtime, market, _ = _running(tmp_path, hub())
    with runtime.deps.http_client() as client:
        remote = find_quant(list_quants(client, REPO), "Q4_K_M")
    assert remote is not None
    with _pulling(remote, runtime.deps.store.root):  # the runtime downloads the same file
        started = market.download(REPO, "Q4_K_M")
        time.sleep(0.6)
        market.cancel(started.id)
        assert _finished(market, timeout=3)["status"] == "cancelled"  # not after the other one
    runtime.stop()
