from collections.abc import Sequence
from math import isfinite
from statistics import median

SHARDS = 5


def grade(ratios: Sequence[float | None], bound: float) -> list[str]:
    if len(ratios) != SHARDS:
        return [f"expected {SHARDS} load shard ratios, found {len(ratios)}"]
    measured = [ratio for ratio in ratios if ratio is not None and isfinite(ratio) and ratio > 0]
    if len(measured) != SHARDS:
        return ["every load shard must report a finite positive head over base ratio"]
    found = median(measured)
    return [f"median head over base ratio {found:.3f}x exceeds the {bound}x bound"] if found > bound else []
