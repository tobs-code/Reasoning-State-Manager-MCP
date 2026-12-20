"""Mess-Helfer für die Performance-Baseline (stdlib + psutil)."""

from __future__ import annotations

import math
import statistics
import time
import tracemalloc
from typing import Callable

import psutil


def summarize(samples_ms: list[float]) -> dict:
    """Median, p95, Min, Max, Mean einer Millisekunden-Stichprobe."""
    ordered = sorted(samples_ms)
    p95_idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {
        "n": len(ordered),
        "min_ms": round(ordered[0], 3),
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(ordered[p95_idx], 3),
        "max_ms": round(ordered[-1], 3),
        "mean_ms": round(statistics.fmean(ordered), 3),
    }


def time_reps(fn: Callable[[], object], *, warmup: int = 3, reps: int = 30) -> tuple[dict, list[float]]:
    """Warmup-Läufe verworfen, danach ``reps``_TIMING-Stichproben.

    Returns (summary, raw_samples_ms).
    """
    for _ in range(warmup):
        fn()
    samples: list[float] = []
    for _ in range(reps):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return summarize(samples), samples


def peak_memory_bytes(fn: Callable[[], object], *, reps: int = 5) -> dict:
    """Median/P95 des tracemalloc-Peaks über ``reps`` Aufrufe.

    Misst Python-Allokationen während des Calls (nicht RSS).
    """
    peaks: list[int] = []
    for _ in range(reps):
        tracemalloc.start()
        fn()
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        peaks.append(peak)
    return {
        "n": len(peaks),
        "median_bytes": int(statistics.median(peaks)),
        "max_bytes": int(max(peaks)),
    }


def rss_bytes() -> int:
    """Resident Set Size des aktuellen Prozesses."""
    return psutil.Process().memory_info().rss
