"""Quantisation formats and their cost/quality trade-offs.

Bits per weight are llama.cpp's averages for each GGUF format (they vary a
little per model). Quality factors are coarse relative ranks used only to
compare options; evals will calibrate them later.
"""

from __future__ import annotations

import itertools

QUANT_BITS_PER_WEIGHT: dict[str, float] = {
    "Q3_K_M": 3.91,
    "Q4_K_M": 4.89,
    "Q5_K_M": 5.69,
    "Q6_K": 6.56,
    "Q8_0": 8.50,
    "MXFP4": 4.25,  # native format of gpt-oss; give exact file sizes in the catalog
}

QUANT_QUALITY: dict[str, float] = {
    "Q3_K_M": 0.90,
    "Q4_K_M": 0.96,
    "Q5_K_M": 0.98,
    "Q6_K": 0.99,
    "Q8_0": 1.00,
    "MXFP4": 1.00,  # the model was released in this format
}

# For formats not in the table above (IQ4_XS, UD-Q4_K_XL, ...), quality is
# interpolated from the real bits per weight. (bits, quality) points:
_QUALITY_BY_BITS = ((2.5, 0.75), (3.9, 0.90), (4.9, 0.96), (5.7, 0.98), (6.6, 0.99), (8.5, 1.00))


def quant_quality(quant: str, bits_per_weight: float) -> float:
    if quant in QUANT_QUALITY:
        return QUANT_QUALITY[quant]
    points = _QUALITY_BY_BITS
    if bits_per_weight <= points[0][0]:
        return points[0][1]
    for (b0, q0), (b1, q1) in itertools.pairwise(points):
        if bits_per_weight <= b1:
            return q0 + (q1 - q0) * (bits_per_weight - b0) / (b1 - b0)
    return 1.0


# KV-cache element types llama.cpp supports (q8_0 for V needs flash attention).
KV_BYTES_PER_ELEMENT: dict[str, float] = {"f16": 2.0, "q8_0": 34 / 32}
KV_QUALITY: dict[str, float] = {"f16": 1.0, "q8_0": 0.99}
KV_TYPES: tuple[str, ...] = tuple(KV_BYTES_PER_ELEMENT)
