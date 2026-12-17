"""Models the user already has in Ollama, used where they lie (no copy).

Ollama keeps each model as a manifest (`manifests/<registry>/<namespace>/<name>/<tag>`,
JSON listing layers by digest) and content-addressed blobs (`blobs/sha256-<hex>`). The
model layer is a plain GGUF file llama.cpp can run; the params layer holds the sampling
settings Ollama runs it with.

Only `manifests/` and `blobs/` under a models directory are ever read: the Ollama home
next to them also holds its private key.

The scanner touches the disk and never raises (an unreadable directory finds nothing);
the parsers are pure.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from meitapo.catalog.spec import Sampling
from meitapo.models.apps import Found

MODEL_LAYER = "application/vnd.ollama.image.model"
PARAMS_LAYER = "application/vnd.ollama.image.params"
DEFAULT_REGISTRY = "registry.ollama.ai"
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_PARAMS_BYTES = 64 * 1024

# llama.cpp's `general.file_type` (enum llama_ftype) -> the quant's usual name.
FILE_TYPES = {
    0: "F32", 1: "F16", 2: "Q4_0", 3: "Q4_1", 7: "Q8_0", 8: "Q5_0", 9: "Q5_1", 10: "Q2_K",
    11: "Q3_K_S", 12: "Q3_K_M", 13: "Q3_K_L", 14: "Q4_K_S", 15: "Q4_K_M", 16: "Q5_K_S",
    17: "Q5_K_M", 18: "Q6_K", 19: "IQ2_XXS", 20: "IQ2_XS", 21: "Q2_K_S", 22: "IQ3_XS",
    23: "IQ3_XXS", 24: "IQ1_S", 25: "IQ4_NL", 26: "IQ3_S", 27: "IQ3_M", 28: "IQ2_S",
    29: "IQ2_M", 30: "IQ4_XS", 31: "IQ1_M", 32: "BF16", 36: "TQ1_0", 37: "TQ2_0", 38: "MXFP4",
}  # fmt: skip
_PARAMS = {"temperature": "temperature", "top_p": "top_p", "top_k": "top_k", "min_p": "min_p"}


class OllamaModel(BaseModel):
    """One model as Ollama lists it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str  # as `ollama ls` shows it: "gemma4:12b-it-qat", "user/model:tag"
    blob: Path  # the GGUF file
    sampling: Sampling | None = None  # from the params layer

    @property
    def model_id(self) -> str:
        """'gemma4:12b-it-qat' -> 'gemma4-12b-it-qat'."""
        return re.sub(r"[^a-z0-9.]+", "-", self.name.lower()).strip("-.") or "model"

    @property
    def source(self) -> str:
        return f"ollama:{self.name}"

    def found(self) -> Found:
        return Found(app="ollama", name=self.name, files=(self.blob,), model_id=self.model_id, sampling=self.sampling)


def model_dirs(env: Mapping[str, str] | None = None, home: Path | None = None) -> tuple[Path, ...]:
    """Where Ollama keeps models: `OLLAMA_MODELS` if set, the user's own `~/.ollama`, and
    the Linux service's home (the official installer runs it as user `ollama`)."""
    env = os.environ if env is None else env
    home = home or Path.home()
    dirs = []
    if env.get("OLLAMA_MODELS"):
        dirs.append(Path(env["OLLAMA_MODELS"]).expanduser())
    dirs.append(home / ".ollama" / "models")
    if sys.platform.startswith("linux"):
        dirs += [Path("/usr/share/ollama/.ollama/models"), Path("/var/lib/ollama/.ollama/models")]
    return tuple(dict.fromkeys(dirs))


def display_name(parts: tuple[str, ...]) -> str:
    """Manifest path parts (registry, namespace..., name, tag) -> the name Ollama shows."""
    registry, *path, tag = parts
    if registry == DEFAULT_REGISTRY and path[:1] == ["library"]:
        path = path[1:]
    repo = "/".join(path) if registry == DEFAULT_REGISTRY else "/".join([registry, *path])
    return f"{repo}:{tag}"


def parse_manifest(text: str) -> tuple[str | None, str | None]:
    """A manifest -> (model layer digest, params layer digest); None where absent."""
    try:
        layers = json.loads(text).get("layers", [])
    except (ValueError, AttributeError):
        return None, None
    found: dict[str, str] = {}
    for layer in layers if isinstance(layers, list) else []:
        if isinstance(layer, dict) and isinstance(layer.get("digest"), str):
            found.setdefault(str(layer.get("mediaType")), layer["digest"])
    return found.get(MODEL_LAYER), found.get(PARAMS_LAYER)


def sampling_from_params(params: dict[str, Any]) -> Sampling | None:
    """Ollama's params layer: what it samples this model with (from the model's page)."""
    found = {name: params[key] for name, key in _PARAMS.items() if isinstance(params.get(key), (int, float))}
    if not found:
        return None
    try:
        return Sampling.model_validate(found)
    except ValueError:
        return None


def quant_of(metadata: Mapping[str, Any]) -> str | None:
    file_type = metadata.get("general.file_type")
    return FILE_TYPES.get(file_type) if isinstance(file_type, int) else None


def carries_projector(tensor_names: list[str]) -> bool:
    """Ollama's own engine merges a vision encoder into the model file (`v.`, `mm.`
    tensors); llama.cpp refuses such a file (it counts the tensors it expects)."""
    return any(name.startswith(("v.", "mm.")) for name in tensor_names)


def blob_path(models_dir: Path, digest: str) -> Path | None:
    match = re.fullmatch(r"sha256[:-]([0-9a-f]{64})", digest)
    return models_dir / "blobs" / f"sha256-{match.group(1)}" if match else None


def find_models(dirs: tuple[Path, ...] | None = None) -> tuple[OllamaModel, ...]:
    """Every Ollama model whose GGUF file can be read. Never raises."""
    found: dict[Path, OllamaModel] = {}
    for root in model_dirs() if dirs is None else dirs:
        manifests = root / "manifests"
        try:
            files = sorted(p for p in manifests.rglob("*") if p.is_file())
        except OSError:
            continue
        for manifest in files:
            model = _read(root, manifest)
            if model is not None:
                found.setdefault(model.blob, model)  # one blob under two names: the first
    return tuple(found.values())


def _read(root: Path, manifest: Path) -> OllamaModel | None:
    try:
        parts = manifest.relative_to(root / "manifests").parts
        if len(parts) < 3 or manifest.stat().st_size > MAX_MANIFEST_BYTES:
            return None
        model_digest, params_digest = parse_manifest(manifest.read_text())
        blob = blob_path(root, model_digest) if model_digest else None
        if blob is None or not os.access(blob, os.R_OK):
            return None
        sampling = None
        params = blob_path(root, params_digest) if params_digest else None
        if params is not None and params.is_file() and params.stat().st_size <= MAX_PARAMS_BYTES:
            loaded = json.loads(params.read_text())
            sampling = sampling_from_params(loaded) if isinstance(loaded, dict) else None
    except (OSError, ValueError):
        return None
    return OllamaModel(name=display_name(parts), blob=blob, sampling=sampling)


class Skipped(BaseModel):
    """A model another app keeps that Meitapo cannot run, and why (`reason` is stable,
    for the UI)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    reason: Literal["vision_in_file", "unreadable"]
    detail: str  # English
    app: str = "ollama"  # "ollama", "lmstudio", "hf-cache"

    def describe(self) -> str:
        return f"{_APP_NAMES.get(self.app, self.app)}'s {self.name} cannot run here: {self.detail}."


_APP_NAMES = {"ollama": "Ollama", "lmstudio": "LM Studio", "hf-cache": "Hugging Face's cache"}
