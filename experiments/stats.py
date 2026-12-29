"""Statistical analysis: exact grid summaries and 10,000-iteration task-family paired bootstrap."""

from __future__ import annotations

from typing import Any

import numpy as np


def paired_family_bootstrap_ci(
    values_a: list[float],
    values_b: list[float],
    *,
    n_resamples: int = 10000,
    seed: int = 990011,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Compute paired difference `mean(A - B)` and percentile (1-alpha) bootstrap CI over independent task families."""
    if len(values_a) != len(values_b):
        raise ValueError("Paired arrays must have identical length")
    n = len(values_a)
    if n == 0:
        return {"n_families": 0, "mean_diff": 0.0, "ci_low": 0.0, "ci_high": 0.0}

    arr_a = np.asarray(values_a, dtype=np.float64)
    arr_b = np.asarray(values_b, dtype=np.float64)
    diffs = arr_a - arr_b
    point = float(np.mean(diffs))

    rng = np.random.default_rng(seed)
    idx = rng.integers(0, n, size=(n_resamples, n))
    boot_means = np.mean(diffs[idx], axis=1)
    lo = float(np.percentile(boot_means, 100.0 * (alpha / 2.0)))
    hi = float(np.percentile(boot_means, 100.0 * (1.0 - alpha / 2.0)))

    return {
        "n_families": n,
        "mean_a": float(np.mean(arr_a)),
        "mean_b": float(np.mean(arr_b)),
        "mean_diff": point,
        "ci_low": lo,
        "ci_high": hi,
        "n_resamples": n_resamples,
    }
