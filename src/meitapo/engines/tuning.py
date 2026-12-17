"""Which llama-server settings are fastest on this machine, for agent work.

What is fastest is not obvious and differs between machines: on a 2017 laptop CPU,
flash attention made prompts 18% faster but generation at long context 35% slower,
and a quantised KV cache (which needs it) was slower than f16. So `meitapo bench
--tune` runs each candidate and keeps the one that makes a typical agent step
fastest. A step is mostly reading new prompt tokens (a tool result) and writing a
short reply (one tool call) at a context that has grown: that is what is scored.
"""

from __future__ import annotations

from meitapo.calibration import EngineFlags
from meitapo.engines.bench import Speeds

AGENT_PROMPT = 800  # new prompt tokens in a typical agent step (a tool result)
AGENT_REPLY = 80  # tokens generated in it (one tool call)


def candidates(placement: str, kv_cache_type: str, physical_cores: int, logical_cores: int) -> list[EngineFlags]:
    """The settings worth trying. A quantised KV cache needs flash attention; prompt
    processing can use the extra hardware threads that generation (memory-bound) cannot,
    which only matters while the CPU does the work."""
    attention = ["on"] if kv_cache_type != "f16" else ["off", "on"]
    batch: list[int | None] = [None]
    if placement != "gpu" and logical_cores > physical_cores:
        batch.append(logical_cores)
    return [EngineFlags(flash_attn=a, threads_batch=b) for a in attention for b in batch]  # type: ignore[arg-type]


def step_seconds(speeds: Speeds) -> float:
    """Seconds for a typical agent step at these speeds."""
    return AGENT_PROMPT / max(speeds.prefill_tps, 1e-6) + AGENT_REPLY / max(speeds.long_decode_tps, 1e-6)


def fastest(tried: list[tuple[EngineFlags, Speeds]]) -> EngineFlags:
    return min(tried, key=lambda pair: step_seconds(pair[1]))[0]
