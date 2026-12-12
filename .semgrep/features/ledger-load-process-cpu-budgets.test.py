def combined(results: dict) -> float | None:
    # ruleid: feature-ledger-load-process-cpu-budgets
    return busiest_window(results["cpu"])


def writer(results: dict) -> float | None:
    # ok: feature-ledger-load-process-cpu-budgets
    return busiest_window([(at, used[0]) for at, used in results["server_cpu"]])
