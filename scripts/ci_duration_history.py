import statistics


def combine(samples: list[dict[str, float]], collected: list[str]) -> dict[str, float]:
    if not samples:
        raise ValueError("No passed dev push run supplied queue durations")
    filled = []
    for sample in samples:
        fallback = statistics.median(sample.values())
        filled.append({node: sample.get(node, fallback) for node in collected})
    return {node: statistics.median(sample[node] for sample in filled) for node in collected}
