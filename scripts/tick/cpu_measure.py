import argparse
import json
import math
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from scripts.tick.engine import CUT, FAILED, LATE, OK, SKIPPED

REQUIRED = ("reap", "quota notice", "dispatch seat", "expert seats")
PLACEMENT = REQUIRED[1:]
OPTIONAL = ("end_s", "lane_deadline_s", "payload_count", "payload_bytes", "rss_bytes", "resource_limits")


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value >= 0


def _identity(source: dict[str, Any], controller: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    captured = source.get("controller", {})
    for key in ("id", "version", "pid"):
        if not captured.get(key) or captured.get(key) != controller.get(key):
            errors.append(f"controller_{key}")
    for stream in ("passes", "steps", "records"):
        for row in source[stream]:
            for key, field in (("id", "controller_id"), ("version", "controller_version"), ("pid", "pid")):
                if field in row and row[field] != captured.get(key):
                    errors.append(f"controller_{key}")
    return errors


def _windows(windows: list[dict[str, Any]]) -> list[str]:
    errors: list[str] = []
    names = [window["name"] for window in windows]
    if not windows or len(set(names)) != len(names):
        errors.append("window_names")
    valid: list[tuple[float, float]] = []
    for window in windows:
        start, end = window["start_ms"], window["end_ms"]
        if not _number(start) or not _number(end) or start >= end:
            errors.append("invalid_window")
        else:
            valid.append((start, end))
    ordered = sorted(valid)
    if any(right[0] < left[1] for left, right in zip(ordered, ordered[1:])):
        errors.append("overlapping_windows")
    return errors


def _index(rows: list[dict[str, Any]], errors: list[str]) -> dict[str, dict[str, dict[str, Any]]]:
    indexed: dict[str, dict[str, dict[str, Any]]] = {}
    for row in rows:
        pass_id, name = row["pass_id"], row["step"]
        by_step = indexed.setdefault(pass_id, {})
        if name in by_step:
            errors.append("duplicate_step")
        by_step[name] = row
    return indexed


def _step(name: str, timing: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
    sample = {
        "step": name,
        "wall_s": timing.get("wall_s"),
        "own_cpu_s": timing.get("own_cpu_s"),
        "timing_outcome": timing.get("outcome"),
        "outcome": record.get("outcome"),
        "lane": record.get("lane"),
        "ready_s": record.get("ready_s"),
        "start_s": record.get("start_s"),
        "scheduler_wall_s": record.get("wall_s"),
        "budget_s": record.get("budget_s"),
    }
    for key in OPTIONAL:
        sample[key] = record.get(key, timing.get(key))
    sample["gaps"] = sorted(key for key, value in sample.items() if value is None)
    return sample


def _coverage(sample: dict[str, Any], errors: list[str]) -> None:
    if sample["step"] not in REQUIRED:
        return
    if any(sample[key] is None for key in ("outcome", "timing_outcome")):
        errors.append("missing_measurement")
    if any(not _number(sample[key]) for key in ("own_cpu_s", "wall_s", "ready_s", "start_s", "budget_s")):
        errors.append("missing_measurement")
    if sample["timing_outcome"] != "success":
        errors.append("timing_outcome")
    if sample["outcome"] != "ok":
        errors.append("placement_outcome" if sample["step"] in PLACEMENT else "reap_outcome")


def _sample(
    row: dict[str, Any],
    timings: dict[str, dict[str, Any]],
    records: dict[str, dict[str, Any]],
    errors: list[str],
) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    for name in sorted(set(timings) | set(records) | set(REQUIRED)):
        sample = _step(name, timings.get(name, {}), records.get(name, {}))
        _coverage(sample, errors)
        steps.append(sample)
    return {
        "pass_id": row["pass_id"],
        "start_ms": row.get("start_ms"),
        "end_ms": row.get("end_ms"),
        "outcome": row.get("outcome"),
        "steps": steps,
    }


def _summary(samples: list[dict[str, Any]]) -> dict[str, Any]:
    steps = [step for sample in samples for step in sample["steps"]]
    reap = sorted(step["wall_s"] for step in steps if step["step"] == "reap" and _number(step["wall_s"]))
    experts = [step for step in steps if step["step"] == "expert seats"]
    cpu = [step["own_cpu_s"] for step in steps]
    return {
        "reap": {
            "count": len(reap),
            "median_s": statistics.median(reap) if reap else None,
            "p95_s": reap[math.ceil(len(reap) * 0.95) - 1] if reap else None,
        },
        "own_cpu_s": round(sum(cpu), 12) if cpu and all(_number(value) for value in cpu) else None,
        "expert_starts": sum(step["outcome"] in (OK, LATE, FAILED, CUT) for step in experts),
        "expert_drops": sum(step["outcome"] in (CUT, LATE, SKIPPED) for step in experts),
        "outcomes": {
            name: dict(sorted(Counter(step["outcome"] or "missing" for step in steps if step["step"] == name).items()))
            for name in REQUIRED
        },
    }


def _selected(row: dict[str, Any], window: dict[str, Any]) -> bool:
    start, end = row.get("start_ms"), row.get("end_ms")
    if not _number(start):
        return False
    if window["start_ms"] <= start < window["end_ms"]:
        return True
    return _number(end) and start < window["end_ms"] and end > window["start_ms"]


def _window(
    source: dict[str, Any],
    window: dict[str, Any],
    timings: dict[str, dict[str, dict[str, Any]]],
    records: dict[str, dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    errors: list[str] = []
    samples: list[dict[str, Any]] = []
    child_cpu: list[dict[str, Any]] = []
    complete = 0
    for row in sorted(source["passes"], key=lambda row: (row.get("start_ms", -1), row["pass_id"])):
        if not _selected(row, window):
            continue
        start, end = row["start_ms"], row.get("end_ms")
        if not _number(end):
            errors.append("missing_pass_end")
        elif start < window["start_ms"] or end > window["end_ms"] or end < start:
            errors.append("partial_pass")
        else:
            complete += 1
        if row.get("outcome") != "success":
            errors.append("pass_outcome")
        pass_id = row["pass_id"]
        samples.append(_sample(row, timings.get(pass_id, {}), records.get(pass_id, {}), errors))
        for name, timing in sorted(timings.get(pass_id, {}).items()):
            child_cpu.append(
                {
                    "pass_id": pass_id,
                    "observed_during": name,
                    "reaped_child_cpu_s": timing.get("reaped_child_cpu_s"),
                }
            )
    if complete < 60:
        errors.append("too_few_passes")
    return {
        **window,
        "complete_passes": complete,
        "accepted": not errors,
        "errors": sorted(set(errors)),
        "samples": samples,
        "summary": _summary(samples),
        "process_global_child_cpu": child_cpu,
    }


def measure(source: dict[str, Any], windows: list[dict[str, Any]], controller: dict[str, Any]) -> dict[str, Any]:
    errors = _identity(source, controller) + _windows(windows)
    if source.get("schema_version") != 1:
        errors.append("schema_version")
    ids = [row["pass_id"] for row in source["passes"]]
    if len(set(ids)) != len(ids):
        errors.append("duplicate_pass")
    if any(not _number(row.get("start_ms")) for row in source["passes"]):
        errors.append("missing_pass_start")
    for stream in ("steps", "records"):
        if any(row["pass_id"] not in ids for row in source[stream]):
            errors.append("orphan_measurement")
    timings = _index(source["steps"], errors)
    records = _index(source["records"], errors)
    results = [_window(source, window, timings, records) for window in windows]
    errors.extend(error for window in results for error in window["errors"])
    return {
        "schema_version": 1,
        "controller": controller,
        "accepted": not errors,
        "errors": sorted(set(errors)),
        "windows": results,
    }


def _parse_window(value: str) -> dict[str, Any]:
    name, start, end = value.split(":")
    return {"name": name, "start_ms": int(start), "end_ms": int(end)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Measure captured tick CPU and placement outcomes without changing the controller."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--controller", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--window", action="append", type=_parse_window, required=True)
    args = parser.parse_args(argv)
    source = json.loads(args.input.read_text())
    controller = {**source["controller"], "id": args.controller, "version": args.version}
    result = measure(source, args.window, controller)
    print(json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return 0 if result["accepted"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
