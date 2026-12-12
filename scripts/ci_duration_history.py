import statistics


def combine(samples: list[dict[str, float]], collected: list[str]) -> dict[str, float]:
    if not samples:
        raise ValueError("No passed dev push run supplied queue durations")
    filled = [{**dict.fromkeys(collected, statistics.median(sample.values())), **sample} for sample in samples]
    return {node: statistics.median(sample[node] for sample in filled) for node in collected}
