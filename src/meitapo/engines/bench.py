"""Measure generation and prompt-processing speed of a running llama-server."""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass

import httpx

_WORDS = (
    "river", "lantern", "copper", "meadow", "signal", "harbor", "violet", "engine", "orchard", "glacier",
    "timber", "quartz", "falcon", "pepper", "canyon", "marble", "thistle", "beacon", "saddle", "comet",
)  # fmt: skip
_TOKENS_PER_SENTENCE = 17  # measured with Qwen3's tokenizer
SHORT_PROMPT = "Write a few sentences about rivers."


@dataclass(frozen=True)
class Speeds:
    short_context: float  # average context while generating
    short_decode_tps: float
    long_context: float
    long_decode_tps: float
    prompt_tokens: int
    prefill_tps: float


def filler_prompt(approx_tokens: int, salt: int = 0) -> str:
    """Deterministic, non-repetitive text of roughly `approx_tokens` tokens.
    (Repetitive text can be cached or predicted unusually fast.)"""
    sentences = []
    for i in range(max(1, approx_tokens // _TOKENS_PER_SENTENCE)):
        a, b, c = _WORDS[(i + salt) % 20], _WORDS[(i * 7 + 3) % 20], _WORDS[(i * 13 + salt) % 20]
        sentences.append(f"Entry {i + 1}: the {a} near the {b} counted {i * 37 % 101} {c}s.")
    return " ".join(sentences)


def measure(
    client: httpx.Client,
    base_url: str,
    *,
    long_prompt_tokens: int = 1024,
    generate: int = 48,
    rounds: int = 2,
    on_step: Callable[[str], None] | None = None,
) -> Speeds:
    """Generation at a short and a long context, and prompt processing at the
    long one; medians of `rounds` runs after a warm-up. The prompt cache is
    off, so every run processes its whole prompt."""

    def run(prompt: str, n_predict: int) -> dict:
        response = client.post(
            f"{base_url}/completion",
            json={
                "prompt": prompt,
                "n_predict": n_predict,
                "ignore_eos": True,  # generate exactly n_predict tokens
                "temperature": 0,
                "cache_prompt": False,
            },
            timeout=httpx.Timeout(10.0, read=1800.0),
        )
        response.raise_for_status()
        return response.json()["timings"]

    step = on_step or (lambda _msg: None)
    step("warm-up")
    run(SHORT_PROMPT, 8)
    short, long = [], []
    for i in range(rounds):
        step(f"short context, run {i + 1}/{rounds}")
        short.append(run(SHORT_PROMPT, generate))
    for i in range(rounds):
        step(f"long context ({long_prompt_tokens} tokens), run {i + 1}/{rounds}")
        long.append(run(filler_prompt(long_prompt_tokens, salt=i), generate))

    def context(samples: list[dict]) -> float:
        return statistics.median(s["prompt_n"] + s["predicted_n"] / 2 for s in samples)

    return Speeds(
        short_context=context(short),
        short_decode_tps=statistics.median(s["predicted_per_second"] for s in short),
        long_context=context(long),
        long_decode_tps=statistics.median(s["predicted_per_second"] for s in long),
        prompt_tokens=int(statistics.median(s["prompt_n"] for s in long)),
        prefill_tps=statistics.median(s["prompt_per_second"] for s in long),
    )
