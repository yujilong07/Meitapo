"""Model catalog: which models exist and what they cost to run."""

from __future__ import annotations

import tomllib
from collections.abc import Iterable, Iterator
from importlib import resources

from meitapo.catalog.spec import ModelSpec, Role


class Catalog:
    def __init__(self, models: Iterable[ModelSpec]) -> None:
        self._models = tuple(models)
        ids = [m.id for m in self._models]
        duplicates = {i for i in ids if ids.count(i) > 1}
        if duplicates:
            raise ValueError(f"duplicate model ids: {sorted(duplicates)}")

    @classmethod
    def from_toml(cls, text: str) -> Catalog:
        data = tomllib.loads(text)
        entries = data.get("models", [])
        for entry in entries:
            if "sampling" in entry:
                entry.setdefault("sampling_from", "catalog")
        return cls(ModelSpec.model_validate(entry) for entry in entries)

    @classmethod
    def load_default(cls) -> Catalog:
        text = resources.files("meitapo.catalog").joinpath("models.toml").read_text(encoding="utf-8")
        return cls.from_toml(text)

    def __iter__(self) -> Iterator[ModelSpec]:
        return iter(self._models)

    def __len__(self) -> int:
        return len(self._models)

    def get(self, model_id: str) -> ModelSpec:
        for model in self._models:
            if model.id == model_id:
                return model
        raise KeyError(model_id)

    def for_role(self, role: Role) -> list[ModelSpec]:
        """Models to offer for a role. One whose successor is here is left out of what
        is recommended; installed, it stays the user's to choose (it is planned by id)."""
        ids = {m.id for m in self._models}
        return [m for m in self._models if role in m.roles and m.superseded_by not in ids]


__all__ = ["Catalog", "ModelSpec", "Role"]
