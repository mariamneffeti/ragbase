"""Pure retrieval metrics and summary helpers for the RAG evaluation harness."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from typing import Any


def _relevant_set(relevant_ids: Iterable[str]) -> set[str]:
    return {str(item) for item in relevant_ids}


def recall_at_k(
    ranked_ids: Sequence[str], relevant_ids: Iterable[str], k: int
) -> float:
    """Return 1.0 if any relevant chunk appears in the top k, else 0.0."""
    if k <= 0:
        return 0.0
    relevant = _relevant_set(relevant_ids)
    if not relevant:
        return 0.0
    return 1.0 if any(str(item) in relevant for item in ranked_ids[:k]) else 0.0


def reciprocal_rank(
    ranked_ids: Sequence[str], relevant_ids: Iterable[str], k: int = 10
) -> float:
    """Return the reciprocal rank of the first relevant chunk within top k."""
    if k <= 0:
        return 0.0
    relevant = _relevant_set(relevant_ids)
    for index, item in enumerate(ranked_ids[:k], start=1):
        if str(item) in relevant:
            return 1.0 / index
    return 0.0


def ndcg_at_k(
    ranked_ids: Sequence[str], relevant_ids: Iterable[str], k: int = 10
) -> float:
    """Binary-relevance nDCG@k (0.0-1.0) for ranked retrieved chunk IDs."""
    relevant = _relevant_set(relevant_ids)
    if k <= 0 or not relevant:
        return 0.0

    dcg = 0.0
    for index, item in enumerate(ranked_ids[:k], start=1):
        if str(item) in relevant:
            dcg += 1.0 / math.log2(index + 1)

    ideal_hits = min(k, len(relevant))
    ideal = sum(1.0 / math.log2(index + 1) for index in range(1, ideal_hits + 1))
    return dcg / ideal if ideal else 0.0


def context_precision_at_k(
    ranked_ids: Sequence[str], relevant_ids: Iterable[str], k: int = 10
) -> float:
    """Fraction of retrieved chunks in the top k that are relevant."""
    if k <= 0:
        return 0.0
    retrieved = list(ranked_ids[:k])
    if not retrieved:
        return 0.0
    relevant = _relevant_set(relevant_ids)
    hits = sum(1 for item in retrieved if str(item) in relevant)
    return hits / len(retrieved)


def mean(values: Iterable[float]) -> float | None:
    items = list(values)
    if not items:
        return None
    return sum(items) / len(items)


def percentile(values: Sequence[float], p: float) -> float | None:
    """Linear-interpolated percentile; returns None for an empty sequence."""
    if not values:
        return None
    if not 0 <= p <= 100:
        raise ValueError("percentile must be between 0 and 100.")
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (p / 100.0) * (len(ordered) - 1)
    lower = math.floor(rank)
    upper = math.ceil(rank)
    if lower == upper:
        return ordered[lower]
    weight = rank - lower
    return ordered[lower] * (1.0 - weight) + ordered[upper] * weight


def flatten_summary(
    summary: Mapping[str, Any], prefix: str = ""
) -> dict[str, float]:
    """Flatten numeric summary values (excluding booleans) for comparisons."""
    flat: dict[str, float] = {}
    for key, value in summary.items():
        name = f"{prefix}{key}" if prefix else key
        if isinstance(value, Mapping):
            flat.update(flatten_summary(value, prefix=f"{name}."))
        elif isinstance(value, bool):
            continue
        elif isinstance(value, (int, float)) and math.isfinite(value):
            flat[name] = float(value)
    return flat


def compare_summaries(
    current: Mapping[str, Any], baseline: Mapping[str, Any]
) -> dict[str, dict[str, float | None]]:
    """Return current/baseline/delta for every numeric metric in either summary."""
    current_flat = flatten_summary(current)
    baseline_flat = flatten_summary(baseline)
    result: dict[str, dict[str, float | None]] = {}
    for key in sorted(set(current_flat) | set(baseline_flat)):
        current_value = current_flat.get(key)
        baseline_value = baseline_flat.get(key)
        delta = (
            current_value - baseline_value
            if current_value is not None and baseline_value is not None
            else None
        )
        result[key] = {
            "current": current_value,
            "baseline": baseline_value,
            "delta": delta,
        }
    return result
