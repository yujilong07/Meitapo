"""Model catalog entries."""

from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from meitapo.catalog.quant import QUANT_BITS_PER_WEIGHT

Role = Literal["main", "guard", "reviewer"]
DEFAULT_QUANTS: tuple[str, ...] = ("Q4_K_M", "Q5_K_M", "Q6_K", "Q8_0")


def family_of(name: str) -> str:
    """Model family from a model name: 'Qwen3.6-35B-A3B' -> 'qwen', 'gpt-oss-20b' -> 'gpt'.

    Models of one family make correlated mistakes; cross-review needs two families.
    """
    match = re.match(r"[A-Za-z]+", name.strip())
    return match.group(0).lower() if match else name.strip().lower()


class Sampling(BaseModel):
    """How the model's authors say to sample from it. None: no recommendation for that
    setting (llama.cpp's default applies)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    temperature: float | None = Field(default=None, ge=0)
    top_p: float | None = Field(default=None, gt=0, le=1)
    top_k: int | None = Field(default=None, ge=0)  # 0: off
    min_p: float | None = Field(default=None, ge=0, le=1)  # 0: off

    def describe(self) -> str:
        parts = [f"{name} {value:g}" for name, value in self.model_dump(exclude_none=True).items()]
        return ", ".join(parts)


class ModelSpec(BaseModel):
    """What the planner needs to know about one model.

    Architecture numbers (layers, KV heads, head size) determine KV-cache size
    per token of context. They come from the model's GGUF header when
    imported, or are typed into models.toml for the seed catalog.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str
    name: str
    family: str
    roles: tuple[Role, ...] = ("main", "reviewer")
    params_b: float = Field(gt=0)  # total parameters, billions
    active_params_b: float | None = Field(default=None, gt=0)  # MoE: used per token
    layers: int = Field(gt=0)
    # Layers that keep a KV cache. Hybrid models (linear attention / SSM
    # layers) have fewer than `layers`; None means all of them.
    kv_layers: int | None = Field(default=None, gt=0)
    kv_heads: int = Field(gt=0)
    head_dim: int = Field(gt=0)
    # Sliding-window attention: this many of the KV layers keep only the last
    # `swa_window` tokens (Gemma 4: 40 of 48 layers, 1024 tokens). Their heads may differ
    # from the full layers' (`kv_heads`, `head_dim` then describe the full layers).
    swa_layers: int = Field(default=0, ge=0)
    swa_window: int | None = Field(default=None, gt=0)
    swa_kv_heads: int | None = Field(default=None, gt=0)
    swa_head_dim: int | None = Field(default=None, gt=0)
    context_max: int = Field(gt=0)
    quants: tuple[str, ...] = DEFAULT_QUANTS
    file_size_gb: dict[str, float] = Field(default_factory=dict)  # exact sizes, when known
    # MoE: the bytes of each quant's file that are expert weights, read from its header
    # (in a mixed file they are not the share of the parameters: gpt-oss 84% vs 91%).
    # Lets a GPU hold every layer but the experts of some (`--n-cpu-moe`).
    expert_size_gb: dict[str, float] = Field(default_factory=dict)
    expert_used_share: float | None = Field(default=None, gt=0, le=1)  # experts one token uses / all
    # The input embedding's and the output matrix's bytes in each quant's file, from its
    # header (0 output: the model reuses the embedding). llama.cpp keeps the embedding in
    # RAM and puts the output matrix on the GPU with any layer, so these place the bytes.
    embedding_size_gb: dict[str, float] = Field(default_factory=dict)
    output_size_gb: dict[str, float] = Field(default_factory=dict)
    quality: float | None = None  # overrides the size-based score below
    gguf_repo: str | None = None  # Hugging Face repo with GGUF files
    # The newer generation's model of about this size: this one is not recommended; installed,
    # it stays the user's to choose.
    superseded_by: str | None = None
    # The authors' sampling settings. In models.toml only to correct or fill in what the
    # model itself does not say; installed models get them from their header or repo.
    sampling: Sampling | None = None
    sampling_from: str | None = None  # where they came from: "gguf", "hf:<repo>", "catalog"

    @model_validator(mode="after")
    def _check(self) -> ModelSpec:
        if self.active_params_b is not None and self.active_params_b > self.params_b:
            raise ValueError(f"{self.id}: active_params_b exceeds params_b")
        if self.kv_layers is not None and self.kv_layers > self.layers:
            raise ValueError(f"{self.id}: kv_layers exceeds layers")
        if self.swa_layers > (self.kv_layers or self.layers):
            raise ValueError(f"{self.id}: swa_layers exceeds the layers that keep a KV cache")
        if self.swa_layers and self.swa_window is None:
            raise ValueError(f"{self.id}: swa_layers needs swa_window")
        unsized = [q for q in self.quants if q not in QUANT_BITS_PER_WEIGHT and q not in self.file_size_gb]
        if unsized:
            raise ValueError(f"{self.id}: quants {unsized} are unknown and have no file_size_gb")
        sized = (*self.file_size_gb, *self.expert_size_gb, *self.embedding_size_gb, *self.output_size_gb)
        stray = [q for q in sized if q not in self.quants]
        if stray:
            raise ValueError(f"{self.id}: sizes for quants not offered: {stray}")
        too_big = [q for q, gb in self.expert_size_gb.items() if gb >= self.file_size_gb.get(q, float("inf"))]
        if too_big:
            raise ValueError(f"{self.id}: expert_size_gb is not below file_size_gb for {too_big}")
        return self

    @property
    def active_b(self) -> float:
        return self.active_params_b or self.params_b

    @property
    def attention_layers(self) -> int:
        return self.kv_layers or self.layers

    @property
    def full_attention_layers(self) -> int:
        """KV layers whose cache grows with the whole context."""
        return self.attention_layers - self.swa_layers

    @property
    def is_moe(self) -> bool:
        return self.active_b < self.params_b

    @property
    def score(self) -> float:
        """Rough capability rank: parameter count, with MoE counted as the
        geometric mean of total and active parameters (a common rule of thumb
        for its dense-equivalent size). Provisional until evals calibrate it."""
        if self.quality is not None:
            return self.quality
        return math.sqrt(self.params_b * self.active_b)
