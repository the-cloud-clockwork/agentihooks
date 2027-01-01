import argparse
import json
from collections.abc import Collection
from pathlib import Path
from typing import Any

from scripts.ci_mutation import beside, kept
from scripts.ci_mutation.clearances import load_clearances
from scripts.ci_mutation.report import evaluate, survivor_text

SELECTION = ".mutation-selection.json"
LISTS = ("failures", "untouched_survivors", "cleared")


def combined_memory(rows: list[dict[str, Any]]) -> dict[str, int]:
    peaks: dict[str, int] = {}
    for row in rows:
        for field, value in row.get("memory", {}).items():
            peaks[field] = max(value, peaks.get(field, 0))
    return peaks


def combined_grade(rows: list[dict[str, Any]]) -> dict[str, Any]:
    chosen = next(
        (row for row in rows if row["status"] == "memory limit"),
        next(
            (row for row in rows if row["status"] == "killed"),
            next((row for row in rows if row["status"] != "survived"), rows[0]),
        ),
    )
    peaks = combined_memory(rows)
    return {**chosen, "memory": peaks} if peaks else chosen


def whole_row(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the one row a mutant keeps, with the times of all its units added up."""
    times = {name: [row[name] for row in rows if name in row] for name in kept.TIMES}
    return {**combined_grade(rows), **{name: sum(found) for name, found in times.items() if found}}


def merge_units(reports: list[dict], cleared: dict) -> list[dict]:
    units = {}
    for report in reports:
        for entry in report.get("units", []):
            unit = units.setdefault(entry["path"], {"lines": set(entry["lines"]), "rows": {}})
            for row in entry["rows"]:
                unit["rows"].setdefault(row["name"], []).append(row)
    return [
        evaluate(path, [combined_grade(rows) for _, rows in sorted(unit["rows"].items())], unit["lines"], cleared)
        for path, unit in sorted(units.items())
    ]


def whole_files(reports: list[dict[str, Any]], missing: bool) -> dict[str, list[dict[str, Any]]]:
    """Return one row per mutant of each file no shard left short. With a measured plan that is a file whose planned
    rows all arrived, else one that every shard reported and none refused."""
    planned: dict[str, int] = {}
    refused: set[str] = set()
    found: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for report in reports:
        planned.update(report.get("planned", {}))
        refused.update(entry["path"] for entry in report["not_mutated"])
        for entry in [*report.get("graded", []), *report.get("units", [])]:
            names = found.setdefault(entry["path"], {})
            for row in entry["rows"]:
                names.setdefault(row["name"], []).append(row)
    return {
        path: [whole_row(rows) for _, rows in sorted(names.items())]
        for path, names in found.items()
        if (sum(map(len, names.values())) == planned[path] if path in planned else not missing and path not in refused)
        and all(row["status"] in kept.SETTLED for rows in names.values() for row in rows)
    }


def merge_reports(reports: list[dict], cleared: dict | None = None) -> dict:
    files, not_mutated = {}, {}
    graded = merge_units(reports, cleared or {})
    for entry in [entry for report in reports for entry in report["files"]] + graded:
        merged = files.setdefault(entry["path"], {"path": entry["path"], "counts": {}, **{key: [] for key in LISTS}})
        for status, count in entry["counts"].items():
            merged["counts"][status] = merged["counts"].get(status, 0) + count
        for key in LISTS:
            merged[key] += entry[key]
    for report in reports:
        for entry in report["not_mutated"]:
            not_mutated.setdefault(entry["path"], entry)
    measurements = [report["shard"] for report in reports if "shard" in report]
    return {
        **({"shards": measurements} if measurements else {}),
        "files": list(files.values()),
        "not_mutated": list(not_mutated.values()),
        "failed": any(report["failed"] for report in reports) or any(entry["failures"] for entry in graded),
    }


def short_shards(reports: dict[int, dict[str, Any]]) -> list[str]:
    """Return every shard whose report lacks an expected or graded count or graded fewer mutants than it owns."""
    short: list[str] = []
    for shard, report in reports.items():
        measurement: dict[str, int] = report.get("shard", {})
        if not {"expected", "graded"} <= measurement.keys() or measurement["graded"] < measurement["expected"]:
            short.append(str(shard))
    return short


def unreported(
    root: Path, reports: list[dict[str, Any]], whole: Collection[str], missing: list[str], short: list[str]
) -> list[dict[str, str]]:
    """Name each planned file a lost or short shard left without all its rows, with the reason; with no report at all
    the plan of the run also names the files it left and the changed files that hold no function."""
    if missing:
        reason = f"no report from mutation shards {', '.join(missing)}"
    elif short:
        reason = f"mutation shards {', '.join(short)} graded fewer mutants than they own"
    else:
        return []
    path = root / kept.PLAN
    plan: dict[str, Any] = json.loads(path.read_text()) if not reports and path.is_file() else {"keys": {}, "left": []}
    chosen = root / SELECTION
    changed: set[str] = set(json.loads(chosen.read_text())) if plan["keys"] and chosen.is_file() else set()
    bare = sorted(changed - plan["keys"].keys() - set(plan["left"]))
    planned = {*plan["keys"], *(name for report in reports for name in report.get("keys", {}))}
    lost = [{"path": name, "reason": reason} for name in sorted(planned - set(whole))]
    left = [{"path": name, "reason": kept.LEFT} for name in plan["left"]]
    return lost + left + [{"path": name, "reason": kept.note({}, name)} for name in bare]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("--shards", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--prefix", default="mutation-report-")
    args = parser.parse_args(argv)
    found = {shard: args.folder / f"{args.prefix}{shard}" / "report.json" for shard in range(args.shards)}
    present = {shard: json.loads(path.read_text()) for shard, path in found.items() if path.is_file()}
    missing = [str(shard) for shard in found if shard not in present]
    short = short_shards(present)
    reports = list(present.values())
    cleared = load_clearances(Path.cwd()) if any(report.get("units") for report in reports) else {}
    merged: dict[str, Any] = merge_reports(reports, cleared)
    merged["failed"] = merged["failed"] or bool(missing) or bool(short)
    if missing:
        merged["missing_shards"] = missing
    whole = whole_files(reports, bool(missing))
    named = {entry["path"] for entry in merged["not_mutated"]}
    lost = unreported(Path.cwd(), reports, whole, missing, short)
    merged["not_mutated"] += [entry for entry in lost if entry["path"] not in named]
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "report.json").write_text(json.dumps(merged) + "\n")
    kept.save(Path.cwd(), args.output / kept.RECORD, reports, whole)
    beside.summarize(beside.describe(merged))
    print(f"Merged {args.shards - len(missing)} of {args.shards} mutation shard reports")
    left = {entry["path"] for entry in merged["not_mutated"]}
    if left and (graded := sorted(whole.keys() - left)):
        print(f"Mutation files graded beside those left out: {', '.join(graded)}")
    if missing:
        print(f"missing mutation shard reports: {', '.join(missing)}")
    if short:
        print(f"mutation shards unmeasured or graded fewer mutants than they own: {', '.join(short)}")
    for entry in merge_units(reports, cleared):
        if entry["failures"]:
            print(survivor_text(entry))
    return int(merged["failed"])


if __name__ == "__main__":
    raise SystemExit(main())
