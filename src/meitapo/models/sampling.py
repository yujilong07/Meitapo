"""The model authors' sampling settings, from the GGUF header or the model's repo.

Every model is tuned for its own settings (Qwen3: temperature 0.6, top_k 20; gpt-oss:
temperature 1.0, top_p 1.0). Run on llama.cpp's generic defaults instead, models
answer worse: they repeat themselves, ramble or cut off. Pure functions: data in,
`Sampling` or None ("no recommendation") out.
"""

from __future__ import annotations

from typing import Any

from meitapo.catalog.spec import Sampling

# What transformers samples with when a generation_config.json turns sampling on and
# leaves a setting out: the authors' setup, so it is their recommendation too.
TRANSFORMERS_DEFAULTS = {"temperature": 1.0, "top_p": 1.0, "top_k": 50, "min_p": 0.0}

_GGUF_KEYS = {
    "temperature": "general.sampling.temp",
    "top_p": "general.sampling.top_p",
    "top_k": "general.sampling.top_k",
    "min_p": "general.sampling.min_p",
}


def from_gguf(metadata: dict[str, Any]) -> Sampling | None:
    """`general.sampling.*` keys, written by whoever made the GGUF (llama.cpp reads them too)."""
    found = {name: metadata[key] for name, key in _GGUF_KEYS.items() if isinstance(metadata.get(key), (int, float))}
    return _valid(found)


def from_generation_config(config: dict[str, Any]) -> Sampling | None:
    """A Hugging Face generation_config.json. Only when it turns sampling on: without
    `do_sample` transformers decodes greedily, which is no advice for a chat (greedy
    small models loop), so that counts as no recommendation."""
    if config.get("do_sample") is not True:
        return None
    found = {name: config[name] for name in _GGUF_KEYS if isinstance(config.get(name), (int, float))}
    return _valid(TRANSFORMERS_DEFAULTS | found)


def _valid(found: dict[str, Any]) -> Sampling | None:
    if not found:
        return None
    try:
        return Sampling.model_validate(found)
    except ValueError:
        return None  # nonsense values (a negative temperature): no recommendation
