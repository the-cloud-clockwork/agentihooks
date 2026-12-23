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


def offset_starts(experts: list[dict[str, float]]) -> int:
    # ruleid: feature-tick-cpu-measurement
    return sum(_number(step["start_s"]) for step in experts)


def outcome_starts(experts: list[dict[str, str]]) -> int:
    # ok: feature-tick-cpu-measurement
    return sum(step["outcome"] in (OK, LATE, FAILED, CUT) for step in experts)


def invented_drops(experts: list[dict[str, str]]) -> int:
    # ruleid: feature-tick-cpu-measurement
    return sum(step["outcome"] in ("skipped", "dropped") for step in experts)


def engine_drops(experts: list[dict[str, str]]) -> int:
    # ok: feature-tick-cpu-measurement
    return sum(step["outcome"] in (CUT, LATE, SKIPPED) for step in experts)
