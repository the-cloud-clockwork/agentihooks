def missing_cpu(row: dict[str, float]) -> float:
    # ruleid: feature-tick-cpu-measurement
    return row.get("own_cpu_s", 0)


def defaulted_cpu(row: dict[str, float]) -> float:
    # ruleid: feature-tick-cpu-measurement
    return row.get("own_cpu_s") or 0


def preserved_cpu(row: dict[str, float]) -> float | None:
    # ok: feature-tick-cpu-measurement
    return row.get("own_cpu_s")


# ruleid: feature-tick-cpu-measurement
def _window(complete: int, errors: list[str]) -> bool:
    if complete < 59:
        errors.append("too_few_passes")
    return not errors


# ok: feature-tick-cpu-measurement
def _window(complete: int, errors: list[str]) -> bool:
    if complete < 60:
        errors.append("too_few_passes")
    return not errors
