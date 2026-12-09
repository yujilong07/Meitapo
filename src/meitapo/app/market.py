"""The model store the user browses: recommended models, a search of Hugging Face, what
is installed, and downloads that run while the model keeps working.

Models are judged by `models/market.py` with the runtime's view of this machine. A
download runs in its own thread and is published as it goes (`market` events); cancelled,
it stops at the next block and its partial file is deleted. Installing never touches the
running model: the user chooses a model (the runtime's `choose`) when it is there.
Removing never takes the files of the model that runs or is being started.

Errors the user sees are Refusals with codes the interface translates.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict

from meitapo.app.events import EventBus
from meitapo.app.runtime import ModelRuntime, RuntimeBusy
from meitapo.catalog import Catalog
from meitapo.download import DownloadError
from meitapo.errors import Refusal
from meitapo.models import market
from meitapo.models.hub import HubError, RemoteQuant, find_quant, list_quants
from meitapo.models.apps import HF_CACHE, LMSTUDIO
from meitapo.models.gguf import GgufError
from meitapo.models.store import NoDiskSpace, NotAModel

log = logging.getLogger(__name__)

PROGRESS_INTERVAL = 0.25  # seconds between published progress updates
KEEP_FINISHED = 20  # finished downloads still listed (the newest)


class Download(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    repo: str
    quant: str
    name: str
    done: int = 0
    total: int = 0
    status: Literal["running", "done", "failed", "cancelled"] = "running"
    error_code: str | None = None
    model_id: str | None = None  # once installed: what to choose


class _Cancelled(Exception):
    pass


class ModelMarket:
    def __init__(self, runtime: ModelRuntime, bus: EventBus) -> None:
        self.runtime = runtime
        self.bus = bus
        self._lock = threading.Lock()
        self._downloads: dict[str, Download] = {}
        self._cancel: dict[str, threading.Event] = {}

    # -- what the interface shows --------------------------------------------------

    def view(self) -> dict:
        with self._lock:
            return {"downloads": [d.model_dump(mode="json") for d in self._downloads.values()]}

    def recommended(self) -> list[dict]:
        """The catalog's models judged for this machine (no network)."""
        profile, prefs, calibration = self._judging()
        catalog = Catalog.load_default()
        offers = market.catalog_offers(catalog, profile, prefs, calibration, self._installed())
        return [o.model_dump(mode="json") for o in offers]

    def installed(self) -> list[dict]:
        """Installed models judged for this machine, with what removing one would do."""
        profile, prefs, calibration = self._judging()
        out = []
        for model in self.runtime.deps.store.list():
            judged = market.offer(model.spec.model_copy(update={"quants": (model.quant,)}), profile, prefs, calibration,
                                  self._installed(), source=model.source.split(":", 1)[0])  # fmt: skip
            in_use = self.runtime.uses(model.id, model.quant)
            out.append({**judged.model_dump(mode="json"), "in_use": in_use, "managed": model.managed})
        return out

    def search(self, query: str) -> list[dict]:
        with self._client() as client:
            try:
                found = market.search(client, query)
            except httpx.HTTPError as exc:
                raise Refusal(f"Hugging Face did not answer: {exc}", "market.offline") from exc
        return [f.model_dump(mode="json") for f in found]

    def offer(self, repo: str) -> dict:
        if not market.valid_repo(repo):
            raise Refusal(f"not a Hugging Face repo id: {repo!r}", "market.bad_repo")
        profile, prefs, calibration = self._judging()
        with self._client() as client:
            try:
                judged = market.remote_offer(
                    client, repo, profile, prefs, calibration, self._installed(), Catalog.load_default()
                )
            except HubError as exc:
                raise Refusal(str(exc), "market.not_found", repo=repo) from exc
            except httpx.HTTPError as exc:
                raise Refusal(f"Hugging Face did not answer: {exc}", "market.offline") from exc
        return judged.model_dump(mode="json")

    # -- a file the user has -----------------------------------------------------------

    def import_file(self, path: str) -> dict:
        """Register a GGUF file the user chose, where it lies (no copy), and return how it
        would run here. Its header is read; nothing else is touched."""
        chosen = Path(path.strip()).expanduser()
        if not path.strip() or not chosen.is_file():
            raise Refusal(f"no such file: {chosen}", "market.import_missing", path=str(chosen))
        if chosen.suffix.lower() != ".gguf":
            raise Refusal(f"{chosen.name} is not a .gguf file", "market.import_not_gguf", name=chosen.name)
        store = self.runtime.deps.store
        try:
            model = store.import_file(chosen)
        except FileNotFoundError as exc:  # a part of a split model is missing
            raise Refusal(str(exc), "market.import_parts", name=chosen.name) from exc
        except NotAModel as exc:
            raise Refusal(str(exc), "market.import_vision", name=chosen.name) from exc
        except (GgufError, ValueError) as exc:  # not a model llama.cpp knows, or a damaged header
            raise Refusal(f"{chosen.name}: {exc}", "market.import_unreadable", name=chosen.name) from exc
        self.runtime.refresh_choices()
        return next(
            o for o in self.installed() if o["model_id"] == model.id and o["fits"] and o["fits"][0]["quant"] == model.quant
        )

    # -- downloads -------------------------------------------------------------------

    def download(self, repo: str, quant: str) -> Download:
        """Start downloading `quant` of `repo`; returns at once."""
        if not market.valid_repo(repo):
            raise Refusal(f"not a Hugging Face repo id: {repo!r}", "market.bad_repo")
        with self._lock:
            if any(d.status == "running" and (d.repo, d.quant) == (repo, quant) for d in self._downloads.values()):
                raise Refusal(f"{repo} {quant} is already downloading", "market.busy")
            started = Download(id=uuid.uuid4().hex[:12], repo=repo, quant=quant, name=repo.split("/", 1)[1])
            self._downloads[started.id] = started
            self._cancel[started.id] = threading.Event()
            self._trim()
        self._publish()
        threading.Thread(target=self._run, args=(started.id,), name=f"download-{started.id}", daemon=True).start()
        return started

    def cancel(self, download_id: str) -> None:
        with self._lock:
            stop = self._cancel.get(download_id)
        if stop is None:
            raise Refusal("no such download", "market.no_download")
        stop.set()

    def remove(self, model_id: str, quant: str) -> None:
        """Delete an installed model (unlist one whose files are not Meitapo's). Never
        while the runtime prepares a model: which files it opens is decided as it goes."""
        try:
            with self.runtime.idle():
                self._remove(model_id, quant)
        except RuntimeBusy as exc:
            raise Refusal("a model is being prepared now", "market.preparing") from exc
        self.runtime.refresh_choices()

    def _remove(self, model_id: str, quant: str) -> None:  # no worker runs (runtime.idle)
        if self.runtime.runs(model_id, quant):
            raise Refusal(f"{model_id} {quant} is the model running now", "market.in_use")
        found = self.runtime.deps.store.find(model_id, quant)
        if found is not None and found.source.startswith("ollama:"):
            # Ollama's models are listed from Ollama itself: unlisted, they come back.
            name = found.source.removeprefix("ollama:")
            raise Refusal(f"{name} belongs to Ollama: remove it there", "market.ollama", name=name)
        if found is not None and found.source.startswith((f"{LMSTUDIO}:", f"{HF_CACHE}:")):
            app, name = found.source.split(":", 1)  # found there again at the next start
            raise Refusal(f"{name} belongs to {app}: remove it there", "market.other_app", name=name, app=app)
        try:
            self.runtime.deps.store.remove(model_id, quant)
        except (KeyError, ValueError) as exc:
            raise Refusal(str(exc), "market.not_installed") from exc

    def _run(self, download_id: str) -> None:
        item = self._downloads[download_id]
        stop = self._cancel[download_id]
        store = self.runtime.deps.store
        last = 0.0

        def progress(done: int, total: int) -> None:
            nonlocal last
            if stop.is_set():
                raise _Cancelled
            now = time.monotonic()
            if now - last >= PROGRESS_INTERVAL or done >= total:
                last = now
                self._update(download_id, done=done, total=total)

        remote: RemoteQuant | None = None
        try:
            with self._client() as client:
                remote = find_quant(list_quants(client, item.repo), item.quant)
                if remote is None:
                    raise HubError(f"{item.repo} has no {item.quant}")
                self._update(download_id, total=remote.size)
                identity = market.identity(Catalog.load_default(), item.repo)
                installed = store.pull(client, remote, identity=identity, progress=progress)
        except _Cancelled:
            self._update(download_id, status="cancelled")
            if remote is not None:
                try:
                    store.discard(remote)  # the user asked it to stop: nothing stays behind
                except OSError:
                    log.exception("cleaning up after download %s", download_id)
            return
        except HubError:
            self._update(download_id, status="failed", error_code="market.not_found")
            return
        except NoDiskSpace:
            self._update(download_id, status="failed", error_code="market.disk")
            return
        except (httpx.HTTPError, DownloadError):
            self._update(download_id, status="failed", error_code="market.offline")
            return
        except OSError as exc:  # the disk: full, or not writable
            code = "market.disk" if "space" in str(exc).lower() else "market.failed"
            self._update(download_id, status="failed", error_code=code)
            return
        except Exception:
            log.exception("download %s failed", download_id)
            self._update(download_id, status="failed", error_code="market.failed")
            return
        finally:
            with self._lock:
                self._cancel.pop(download_id, None)
        self._update(download_id, status="done", model_id=installed.id, done=remote.size, total=remote.size)
        self.runtime.refresh_choices()

    # -- helpers ---------------------------------------------------------------------

    def _update(self, download_id: str, **changes: object) -> None:
        with self._lock:
            current = self._downloads.get(download_id)
            if current is None:
                return
            self._downloads[download_id] = current.model_copy(update=changes)
        self._publish()

    def _trim(self) -> None:
        finished = [k for k, d in self._downloads.items() if d.status != "running"]
        for key in finished[: max(0, len(finished) - KEEP_FINISHED)]:
            del self._downloads[key]

    def _publish(self) -> None:
        self.bus.publish("market", **self.view())

    def _installed(self) -> set[tuple[str, str]]:
        return {(m.id, m.quant) for m in self.runtime.deps.store.list()}

    def _judging(self) -> tuple:
        judging = self.runtime.judging()
        if judging is None:
            raise Refusal("the hardware is not known yet", "market.not_ready")
        return judging

    def _client(self) -> httpx.Client:
        return self.runtime.deps.http_client()
