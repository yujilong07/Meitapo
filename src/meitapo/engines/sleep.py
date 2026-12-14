"""Whether the computer slept, and whether the running model survives it.

Seen on 2026-12-13 (a laptop with an RTX GPU, CUDA): the lid closed while the model
wrote; the driver could not save the GPU's memory (NV_ERR_NO_MEMORY, little RAM free), and
after waking llama-server spun in cudaStreamSynchronize at 100% CPU, the GPU idle, its
/health still "ok". A request to it never ends, and the next one waits behind it.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable

from meitapo.hardware.types import Backend
from meitapo.planner import Assignment

# Seconds of sleep that count. The clocks below measure sleep itself (a clock set
# forward does not count), except the wall clock where neither pair exists.
SLEPT = 5.0


def _clocks() -> tuple[float, float]:
    """(a clock that runs while the computer sleeps, one that stops), in seconds."""
    if sys.platform == "win32":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        still = ctypes.c_ulonglong()  # 100 ns units, time asleep left out
        kernel32.QueryUnbiasedInterruptTime(ctypes.byref(still))
        return kernel32.GetTickCount64() / 1e3, still.value / 1e7  # since boot, sleep included
    if hasattr(time, "CLOCK_BOOTTIME"):  # Linux: since boot, sleep included
        return time.clock_gettime(time.CLOCK_BOOTTIME), time.monotonic()
    if hasattr(time, "CLOCK_UPTIME_RAW"):  # macOS: CLOCK_MONOTONIC runs in sleep, UPTIME_RAW stops
        return time.clock_gettime(time.CLOCK_MONOTONIC), time.clock_gettime(time.CLOCK_UPTIME_RAW)
    return time.time(), time.monotonic()


class SleepWatch:
    """How long the computer slept between two looks."""

    def __init__(self, clocks: Callable[[], tuple[float, float]] = _clocks) -> None:
        self._clocks = clocks
        self._last = clocks()

    def slept(self) -> float:
        """Seconds asleep since the last look (or since it was made)."""
        awake, still = self._clocks()
        gap = (awake - self._last[0]) - (still - self._last[1])
        self._last = (awake, still)
        return max(gap, 0.0)


def lost_in_sleep(a: Assignment) -> bool:
    """A model with layers on a GPU may not survive sleep (the driver must save that
    memory and may fail): it is started again. RAM survives sleep, and macOS keeps a model
    on Apple's GPUs as RAM, so a model in RAM or on Metal goes on as it was. An integrated
    GPU elsewhere (Vulkan) is started again too: whether its driver keeps the model is not
    known, and a restart costs seconds where a hang costs the task (decision 70)."""
    return a.gpu_layers > 0 and a.backend is not Backend.METAL
