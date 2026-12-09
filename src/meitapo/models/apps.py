"""Models other apps keep on this machine, used where they lie (no copy).

- LM Studio: `<models>/<publisher>/<repo>/<file>.gguf` under `~/.lmstudio/models` (its
  folder since 0.3) or `~/.cache/lm-studio/models` (before). A folder the user chose in
  LM Studio is not read from its settings (they are not documented): such a model is
  added from a file in the store.
- Hugging Face's download cache (`huggingface_hub`, `llama.cpp -hf` with it):
  `<hub>/models--<org>--<repo>/snapshots/<revision>/<file>.gguf`, where `<hub>` is
  `HF_HUB_CACHE`, else `HF_HOME/hub`, else `$XDG_CACHE_HOME/huggingface/hub`.

Only `.gguf` files in those folders are looked at; image add-ons (`mmproj-*`) beside a
model are not models. Ollama has its own reader (models/ollama.py). The scanners touch
the disk and never raise (an unreadable folder finds nothing).
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from meitapo.catalog.spec import Sampling
from meitapo.models.derive import SPLIT_RE, model_id_from_filename

LMSTUDIO = "lmstudio"
HF_CACHE = "hf-cache"
MAX_FILES = 500  # per folder: a cache this big is not looked through further


class Found(BaseModel):
    """A model another app keeps here."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    app: str  # "ollama", "lmstudio", "hf-cache"
    name: str  # as that app shows it
    files: tuple[Path, ...]  # the GGUF file, or every part of a split one
    model_id: str
    repo: str | None = None  # the Hugging Face repo it came from, when known
    sampling: Sampling | None = None  # that app's own settings for it (Ollama's params)

    @property
    def source(self) -> str:
        return f"{self.app}:{self.name}"


def lmstudio_dirs(home: Path | None = None) -> tuple[Path, ...]:
    home = home or Path.home()
    return (home / ".lmstudio" / "models", home / ".cache" / "lm-studio" / "models")


def hf_cache_dir(env: Mapping[str, str] | None = None, home: Path | None = None) -> Path:
    env = os.environ if env is None else env
    if env.get("HF_HUB_CACHE"):
        return Path(env["HF_HUB_CACHE"]).expanduser()
    if env.get("HF_HOME"):
        return Path(env["HF_HOME"]).expanduser() / "hub"
    cache = Path(env["XDG_CACHE_HOME"]).expanduser() if env.get("XDG_CACHE_HOME") else (home or Path.home()) / ".cache"
    return cache / "huggingface" / "hub"


def find_lmstudio(dirs: tuple[Path, ...] | None = None) -> tuple[Found, ...]:
    found: dict[Path, Found] = {}
    for root in lmstudio_dirs() if dirs is None else dirs:
        for file in _ggufs(root):
            parts = file.relative_to(root).parts
            if len(parts) < 3:  # <publisher>/<repo>/<file>
                continue
            files = _parts(file)
            if files is None:
                continue
            repo = f"{parts[0]}/{parts[1]}"
            name = f"{repo}/{'/'.join(parts[2:])}"
            found.setdefault(file.resolve(), _found(LMSTUDIO, name, files, repo))
    return tuple(found.values())


def find_hf_cache(hub: Path | None = None) -> tuple[Found, ...]:
    hub = hf_cache_dir() if hub is None else hub
    found: dict[Path, Found] = {}
    try:
        repos = sorted(p for p in hub.iterdir() if p.is_dir() and p.name.startswith("models--"))
    except OSError:
        return ()
    for folder in repos:
        repo = folder.name.removeprefix("models--").replace("--", "/", 1)
        for snapshot in _snapshots(folder):
            for file in _ggufs(snapshot):
                files = _parts(file)
                if files is None:
                    continue
                name = f"{repo}/{file.relative_to(snapshot).as_posix()}"
                # The same file in two revisions is one blob: listed once.
                found.setdefault(file.resolve(), _found(HF_CACHE, name, files, repo))
    return tuple(found.values())


def find_all() -> tuple[Found, ...]:
    """Every model LM Studio and Hugging Face's cache keep here. Never raises."""
    return (*find_lmstudio(), *find_hf_cache())


def _found(app: str, name: str, files: tuple[Path, ...], repo: str) -> Found:
    return Found(app=app, name=name, files=files, model_id=model_id_from_filename(files[0].name), repo=repo)


def _snapshots(folder: Path) -> list[Path]:
    """The revision `refs/main` names first (the one the app uses), then the others."""
    try:
        main = (folder / "refs" / "main").read_text().strip()
    except OSError:
        main = ""
    try:
        snapshots = [p for p in (folder / "snapshots").iterdir() if p.is_dir()]
    except OSError:
        return []
    return sorted(snapshots, key=lambda p: p.name != main)


def _ggufs(root: Path) -> list[Path]:
    """`.gguf` model files under `root`: not image add-ons, not later parts of a split model."""
    out: list[Path] = []
    try:
        for dirpath, _dirs, names in os.walk(root, followlinks=False):
            for name in sorted(names):
                if not name.lower().endswith(".gguf") or name.lower().startswith("mmproj"):
                    continue
                split = SPLIT_RE.search(name)
                if split and int(split.group(1)) != 1:
                    continue
                out.append(Path(dirpath) / name)
                if len(out) >= MAX_FILES:
                    return out
    except OSError:
        return out
    return out


def _parts(first: Path) -> tuple[Path, ...] | None:
    """Every part of the model whose first file this is; None when one is missing or
    unreadable (a download in progress)."""
    match = SPLIT_RE.search(first.name)
    if not match:
        return (first,) if os.access(first, os.R_OK) else None
    total = int(match.group(2))
    prefix = first.name[: match.start()]
    parts = tuple(first.with_name(f"{prefix}-{i:05d}-of-{total:05d}.gguf") for i in range(1, total + 1))
    return parts if all(os.access(p, os.R_OK) for p in parts) else None

