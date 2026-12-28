import argparse
import json
import math
import time
from collections import defaultdict
from collections.abc import Iterable
from statistics import median
from typing import Any

from scripts.swarm.timing import HISTORY_LIMIT, pass_errors

PAGE_SIZE = 256
CLOCK_APART_MS = 60_000


def p95(values: list[float]) -> float | None:
    return sorted(values)[math.ceil(len(values) * 0.95) - 1] if values else None


def summarize(
    passes: list[dict[str, Any]], steps: list[dict[str, Any]], records: Iterable[dict[str, Any]] = ()
) -> dict[str, Any]:
    ordered = sorted(passes, key=lambda row: row["start_ms"])
    identities = {row["pass_id"] for row in ordered}
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    present: set[str] = set()
    orphan = 0
    for row in steps:
        if row["pass_id"] not in identities:
            orphan += 1
            continue
        present.add(row["pass_id"])
        if row["step"] != "run_tick":
            grouped[row["step"]].append(row)
    costs = {name: sum(row["own_cpu_s"] for row in rows) for name, rows in grouped.items()}
    cpu = sum(costs.values())
    kept = [row for row in records if row["pass_id"] in identities]
    gaps = [max(0.0, (right["start_ms"] - left["end_ms"]) / 1000) for left, right in zip(ordered, ordered[1:])]
    return {
        "pass_count": len(ordered),
        "pass_p95_s": p95([row["wall_s"] for row in ordered]),
        "gap_p95_s": p95(gaps),
        "gap_max_s": max(gaps) if gaps else None,
        "passes_without_steps": len(identities - present),
        "orphan_steps": orphan,
        "steps": [
            {
                "step": name,
                "count": len(rows),
                "median_s": median(row["wall_s"] for row in rows),
                "p95_s": p95([row["wall_s"] for row in rows]),
                "cpu_share": 100 * costs[name] / cpu if cpu else 0.0,
                "process_child_cpu_s": sum(row["reaped_child_cpu_s"] for row in rows),
            }
            for name, rows in sorted(grouped.items(), key=lambda item: (-costs[item[0]], item[0]))
        ],
        "lanes": lane_shares([row for rows in grouped.values() for row in rows], cpu),
        "critical_end_p95_s": p95([row["critical_end_s"] for row in ordered if "critical_end_s" in row]),
        "records": outcomes(kept),
        "ready_gaps": ready_gaps(kept),
        "rows_read_max": max((row["rows_read"] for row in ordered if "rows_read" in row), default=None),
    }


def outcomes(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return one row of outcome columns per step name from ``tick:records`` rows, sorted by name."""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in records:
        grouped[row["step"]].append(row)
    return [
        {
            "step": name,
            "records": len(rows),
            "late_share": 100 * sum(row["outcome"] == "late" for row in rows) / len(rows),
            "abandoned": sum(row["abandoned"] for row in rows),
            "held": sum(row["held"] for row in rows),
            "skipped": sum(row["skipped"] for row in rows),
            "dropped": sum(row["dropped"] for row in rows),
        }
        for name, rows in sorted(grouped.items())
    ]


def ready_gaps(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return each step's count, median and largest gap from becoming ready to starting its run, read from the
    ``tick:records`` rows that carry a ready time and whose run started, sorted by name."""
    grouped: dict[str, list[float]] = defaultdict(list)
    for row in records:
        if "ready_s" in row and not row["skipped"] and not row["held"]:
            grouped[row["step"]].append(row["start_s"] - row["ready_s"])
    return [
        {"step": name, "count": len(gaps), "median_s": median(gaps), "max_s": max(gaps)}
        for name, gaps in sorted(grouped.items())
    ]


def lane_shares(steps: list[dict[str, Any]], cpu: float) -> list[dict[str, Any]]:
    """Return each recorded lane's step count and its percent of ``cpu``; steps recorded without a lane are left out."""
    lanes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in steps:
        if "lane" in row:
            lanes[row["lane"]].append(row)
    return [
        {
            "lane": lane,
            "count": len(rows),
            "cpu_share": 100 * sum(row["own_cpu_s"] for row in rows) / cpu if cpu else 0.0,
        }
        for lane, rows in sorted(lanes.items())
    ]


def history(store: Any, slug: str, stream: str, limit: int, since: str = "-") -> list[dict[str, Any]]:
    """Return up to ``limit`` records of ``stream``, newest first, none stored before the row id ``since``."""
    records: list[dict[str, Any]] = []
    cursor = "+"
    for offset in range(0, limit, PAGE_SIZE):
        count = min(PAGE_SIZE, limit - offset)
        rows = store.redis.xrevrange(store.key(slug, stream), max=cursor, min=since, count=count)
        if not rows:
            break
        records.extend(json.loads(fields["record"]) for _, fields in rows)
        cursor = f"({rows[-1][0]}"
    return records


def running(store: Any, slug: str, steps: list[dict[str, Any]], since: str) -> dict[str, Any] | None:
    """Return the pass that holds the tick lock and its count of ``steps``, None when none runs or it stored no step. A
    pass that ended has a pass row stored after ``since``."""
    from scripts.swarm import controller

    if not controller.ticking(store, slug):
        return None
    ended = {row["pass_id"] for row in history(store, slug, "tick:passes", HISTORY_LIMIT, since)}
    going = [row["pass_id"] for row in steps if row.get("pass_id") and row["pass_id"] not in ended]
    return {"pass_id": going[0], "steps": going.count(going[0])} if going else None


def read(store: Any, slug: str, passes: int) -> dict[str, Any]:
    """Report the newest ``passes``, reading step and record rows back to the start of the oldest one only."""
    selected = history(store, slug, "tick:passes", passes)
    identities = {row["pass_id"] for row in selected}
    since = str(max(0, min(row["start_ms"] for row in selected) - CLOCK_APART_MS)) if selected else "-"
    steps = history(store, slug, "tick:steps", HISTORY_LIMIT, since)
    others = [row for row in steps if row.get("pass_id") not in identities]
    kept = [row for row in steps if row.get("pass_id") in identities]
    report = summarize(selected, kept, history(store, slug, "tick:records", HISTORY_LIMIT, since))
    going = running(store, slug, others, since) if others else None
    return {**report, "pass_errors": pass_errors(store, slug), "running": going}


def pass_count(value: str) -> int:
    count = int(value)
    if not 1 <= count <= 50000:
        raise argparse.ArgumentTypeError("passes must be between 1 and 50000")
    return count


def seconds(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.3f}s"


def command(store: Any, args: argparse.Namespace) -> None:
    report = read(store, args.slug, args.passes)
    print(f"Tick report: {report['pass_count']} recorded passes")
    if going := report.get("running"):
        print(f"Pass still running, not counted: {going['pass_id']}, {going['steps']} steps so far")
    print(f"Pass p95: {seconds(report['pass_p95_s'])}")
    print(f"Gap p95: {seconds(report['gap_p95_s'])}; largest gap: {seconds(report['gap_max_s'])}")
    print(f"Passes without retained steps: {report['passes_without_steps']}")
    print("Step  Count  Median  P95  CPU share  Process wide child CPU")
    for row in report["steps"]:
        print(
            f"{row['step']}  {row['count']}  {seconds(row['median_s'])}  {seconds(row['p95_s'])}  {row['cpu_share']:.2f}%"
            f"  {seconds(row['process_child_cpu_s'])}"
        )
    for row in report["lanes"]:
        print(f"Lane {row['lane']}  {row['count']} steps  {row['cpu_share']:.2f}% CPU share")
    print(f"Critical lane end p95: {seconds(report['critical_end_p95_s'])}")
    print(f"Task rows read per pass, most: {report.get('rows_read_max') or 'n/a'}")
    print("Step  Records  Late share  Abandoned  Held  Skipped  Dropped")
    for row in report["records"]:
        print(
            f"{row['step']}  {row['records']}  {row['late_share']:.2f}%  {row['abandoned']}  {row['held']}"
            f"  {row['skipped']}  {row['dropped']}"
        )
    print("Step  Ready to start median  Ready to start max")
    for row in report.get("ready_gaps", []):
        print(f"{row['step']}  {seconds(row['median_s'])}  {seconds(row['max_s'])}")
    print(
        "CPU share uses the own thread CPU of retained steps, excluding the whole pass. Process wide child CPU counts"
        " every child the tick reaped while the step ran, so steps can count the same child."
    )
    errors = report.get("pass_errors", [])
    print(f"Pass errors, newest first: {len(errors)}")
    for row in errors:
        ended = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(row["end_ms"] / 1000))
        named = "".join(f"  {key} {row[key]}" for key in ("step", "call") if row.get(key))
        print(f"{row['pass_id']}  {ended}  {row['error']}{named}")
