"""Measure generation and prompt-processing speed of a running llama-server."""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from meitapo.calibration import BenchResult, EngineFlags
from meitapo.catalog.estimate import active_bytes_per_token, gpu_read_share, kv_read_bytes, ram_weight_bytes
from meitapo.catalog.spec import ModelSpec
from meitapo.planner import Assignment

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
    on_gpu: bool = False,
    on_step: Callable[[str], None] | None = None,
) -> Speeds:
    """Generation at a short and a long context, and prompt processing at the
    long one; medians of `rounds` runs after a warm-up. The prompt cache is off, so
    every run processes its whole prompt.

    `on_gpu`: a GPU backend builds its kernels for each batch shape the first time it
    meets it (Vulkan on an RTX 4060 compiled shaders for 17 s: prompts measured 58 tok/s
    instead of 7,000, and a 512-token warm-up was not enough). So on a GPU the warm-up
    also reads a prompt as long as the measured one. CPU backends build nothing."""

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
    if on_gpu:
        run(filler_prompt(long_prompt_tokens, salt=rounds + 7), 4)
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


def bench_result(
    spec: ModelSpec, a: Assignment, speeds: Speeds, *, threads: int, flags: EngineFlags | None = None
) -> BenchResult:
    """A measurement of a running assignment, as the calibration keeps it."""
    return BenchResult(
        model_id=a.model_id,
        quant=a.quant,
        placement=a.placement.value,
        gpu_layers=a.gpu_layers,
        cpu_expert_layers=a.cpu_expert_layers,
        threads=threads,
        active_bytes_per_token=active_bytes_per_token(spec, a.quant),
        gpu_share=gpu_read_share(spec, a.quant, a.gpu_layers, a.cpu_expert_layers),
        ram_weight_bytes=ram_weight_bytes(spec, a.quant, a.gpu_layers, a.cpu_expert_layers),
        layers_as_planned=True,  # launched with engines.server.engine_layers
        active_params_b=spec.active_b,
        kv_cache_type=a.kv_cache_type,
        # What each token between the two measured contexts added to the reads: the
        # slope between them is that over the attention bandwidth.
        kv_bytes_per_token=(kv_read_bytes(spec, round(speeds.long_context)) - kv_read_bytes(spec, round(speeds.short_context)))
        / max(speeds.long_context - speeds.short_context, 1),
        short_context=speeds.short_context,
        short_decode_tps=speeds.short_decode_tps,
        long_context=speeds.long_context,
        long_decode_tps=speeds.long_decode_tps,
        prompt_tokens=speeds.prompt_tokens,
        prefill_tps=speeds.prefill_tps,
        flags=flags or EngineFlags(),
    )
