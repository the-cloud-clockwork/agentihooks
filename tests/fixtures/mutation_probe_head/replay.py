import argparse
import gzip
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from collections import Counter
from pathlib import Path
from typing import Any

from scripts.ci_mutation import measured, probe, probed
from scripts.ci_mutation.plan import SHARD_SETUP_SECONDS
from scripts.ci_mutation.runner import prepare_git_inputs
from scripts.ci_mutation.scope import discover_changes
from scripts.ci_mutation.stats import SharedStats, stats_key, write_part


def _numeric_statistics(row: dict[str, Any]) -> bool:
    import math

    return (
        row["status"] == 0
        and math.isfinite(row["cpu"])
        and row["cpu"] > 0
        and all(math.isfinite(seconds) and seconds >= 0 for seconds in row["durations"].values())
    )


def _supplemental_cases(data: dict[str, Any]) -> dict[str, set[str]]:
    if hashlib.sha256(json.dumps(data["results"], sort_keys=True).encode()).hexdigest() != data["results_sha256"]:
        raise ValueError("The supplemental statistics changed")
    expected = set(data["collected"])
    observed: set[str] = set()
    cases: dict[str, set[str]] = {}
    for row in data["results"]:
        valid = (
            {name.partition("::")[0] for name in row["files"]} == {data["path"]},
            set(row["durations"]) <= expected,
            all(set(nodes) <= set(row["durations"]) for nodes in row["tests"].values()),
            all(name.startswith("scripts.ci_gate_queue.") for name in row["tests"]),
        )
        if not _numeric_statistics(row) or not all(valid):
            raise ValueError("The supplemental statistics do not describe the isolated collection")
        observed.update(row["durations"])
        for function, nodes in row["tests"].items():
            cases.setdefault(function, set()).update(nodes)
    if observed != expected:
        raise ValueError("The supplemental collection is incomplete")
    return cases


def _supplemental_evidence(folder: Path, data: dict[str, Any], selected: dict[str, Any]) -> None:
    raw = folder / "supplemental-stats/part-0.json"
    collection = folder / "supplemental-collection.log"
    if not raw.is_file() or not collection.is_file():
        raise ValueError("The supplemental raw evidence is missing")
    if (
        hashlib.sha256(raw.read_bytes()).hexdigest() != data["raw_part_sha256"]
        or hashlib.sha256(collection.read_bytes()).hexdigest() != data["collection_sha256"]
    ):
        raise ValueError("The supplemental raw evidence changed")
    part = json.loads(raw.read_text())
    isolated = {name: (lines, [data["path"]]) for name, (lines, _) in selected.items()}
    if (
        part["key"] != stats_key(data["head"], isolated)
        or part["key"] != data["stats_key"]
        or (part["part"], part["parts"]) != (0, 1)
        or part["results"] != data["results"]
    ):
        raise ValueError("The supplemental raw statistics do not match their requested inputs")
    collected = sorted(line for line in collection.read_text().splitlines() if line.startswith(f"{data['path']}::"))
    if collected != sorted(data["collected"]):
        raise ValueError("The supplemental descriptor differs from the independent collection")


def _supplement(
    folder: Path, source: Path, engine: Path, selected: dict[str, Any], recorded: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, set[str]]]:
    descriptor = folder / "supplemental.json"
    if not descriptor.is_file():
        return {}, {}
    data = json.loads(descriptor.read_text())
    path = data["path"]
    expected = set(data["collected"])
    if (
        path != "tests/test_ci_queue_order_direct.py"
        or data["requested"] != [path]
        or not expected
        or set(data["first"]) != expected
        or any(node.partition("::")[0] != path for node in expected)
    ):
        raise ValueError("Only the measured direct test module may supplement this replay")
    content = subprocess.check_output(["git", "show", f"{data['head']}:{path}"], cwd=engine)
    if hashlib.sha256(content).hexdigest() != data["sha256"]:
        raise ValueError("The supplemental test module changed")
    originals = {
        "scripts/ci_gate_queue.py",
        *(selector.partition("::")[0] for selector in recorded["selection"]["scripts/ci_gate_queue.py"]),
    }
    for original in originals:
        retained = subprocess.check_output(["git", "show", f"{data['head']}:{original}"], cwd=engine)
        if retained != (source / original).read_bytes():
            raise ValueError("The supplemental commit changes a retained source or test")
    _supplemental_evidence(folder, data, selected)
    cases = _supplemental_cases(data)
    (source / path).write_bytes(content)
    for _, tests in selected.values():
        tests.append(path)
    recorded["direct"]["scripts.ci_gate_queue."].append(path)
    recorded["results"].extend(data["results"])
    recorded["first"].extend(sorted({node.partition("[")[0] for node in data["first"]}))
    return {key: value for key, value in data.items() if key != "results"}, cases


def _measure_direct(folder: Path, head: str) -> None:
    import sys
    import time

    from scripts.ci_mutation.runner import mutate_files

    if (folder / "supplemental.json").exists():
        raise ValueError("The supplemental collection already exists")
    source, _, selected, _ = prepare(folder)
    engine = Path(__file__).resolve().parents[3]
    path = "tests/test_ci_queue_order_direct.py"
    content = subprocess.check_output(["git", "show", f"{head}:{path}"], cwd=engine)
    (source / path).write_bytes(content)
    collection = subprocess.check_output(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-o", "addopts=", "--color=no", path],
        cwd=source,
        text=True,
        timeout=1080,
    )
    collected = sorted(line for line in collection.splitlines() if line.startswith(f"{path}::"))
    (folder / "supplemental-collection.log").write_text(collection)
    chosen = {name: (lines, [path]) for name, (lines, _) in selected.items()}
    stats = SharedStats(folder / "supplemental-stats", head, (0, 1))
    stats.folder.mkdir(parents=True)
    work = folder / "supplemental-work"
    work.mkdir()
    os.environ.pop("MUTATION_STATS_CACHE", None)
    _, reason = mutate_files(source, work, chosen, time.monotonic() + 1080, (0, 1), stats)
    if reason:
        raise ValueError(reason)
    part = json.loads((stats.folder / "part-0.json").read_text())
    data = {
        "head": head,
        "run": os.environ.get("GITHUB_RUN_ID"),
        "path": path,
        "sha256": hashlib.sha256(content).hexdigest(),
        "results": part["results"],
        "first": collected,
        "requested": [path],
        "collected": collected,
        "results_sha256": hashlib.sha256(json.dumps(part["results"], sort_keys=True).encode()).hexdigest(),
        "stats_key": part["key"],
        "raw_part_sha256": hashlib.sha256((stats.folder / "part-0.json").read_bytes()).hexdigest(),
        "collection_sha256": hashlib.sha256(collection.encode()).hexdigest(),
    }
    _supplemental_cases(data)
    (folder / "supplemental.json").write_text(json.dumps(data, indent=2) + "\n")


def prepare(folder: Path) -> tuple[Path, SharedStats, dict[str, Any], dict[str, Any]]:
    engine = Path(__file__).resolve().parents[3]
    fixture = Path(__file__).with_name("recorded.json.gz")
    recorded = json.loads(gzip.decompress(fixture.read_bytes()))
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "source"
    if not source.is_dir():
        source.mkdir()
        archive = folder / "source.tar"
        with archive.open("wb") as stream:
            subprocess.run(["git", "archive", recorded["head"]], cwd=engine, stdout=stream, check=True)
        with tarfile.open(archive) as retained:
            retained.extractall(source, filter="data")
        prepare_git_inputs(engine, source)
        subprocess.run(["git", "update-ref", "--no-deref", "HEAD", recorded["head"]], cwd=source, check=True)
        subprocess.run(["git", "read-tree", recorded["head"]], cwd=source, check=True)
    shutil.rmtree(source / "scripts/ci_mutation")
    shutil.copytree(engine / "scripts/ci_mutation", source / "scripts/ci_mutation")
    changes = discover_changes(source, [recorded["base"]], recorded["head"])
    selected = {path: (lines, recorded["selection"][path]) for path, lines in changes.items()}
    paths = sorted({*selected, *(test.partition("::")[0] for _, tests in selected.values() for test in tests)})
    hashes = {}
    for path in paths:
        expected = subprocess.check_output(["git", "show", f"{recorded['head']}:{path}"], cwd=engine)
        actual = (source / path).read_bytes()
        if actual != expected:
            raise ValueError(f"Retained source or test changed: {path}")
        hashes[path] = hashlib.sha256(actual).hexdigest()
    direct = {"scripts/ci_gate_queue.py": recorded["direct"]["scripts.ci_gate_queue."]}
    (source / ".mutation-direct.json").write_text(json.dumps(direct))
    stats = SharedStats(folder / "stats", recorded["head"])
    key = stats_key(stats.head, selected)
    if key not in recorded["original_plan"]["keys"]:
        raise ValueError("The retained commit or selected inputs differ from their original stats")
    original_key = key
    supplemental, additions = _supplement(folder, source, engine, selected, recorded)
    if supplemental:
        stats = SharedStats(stats.folder, supplemental["head"])
        direct["scripts/ci_gate_queue.py"] = recorded["direct"]["scripts.ci_gate_queue."]
        (source / ".mutation-direct.json").write_text(json.dumps(direct))
        key = stats_key(stats.head, selected)
    write_part(stats.group(0).folder / "part-0.json", key, (0, 1), recorded["results"])
    previous = Path.cwd()
    os.chdir(source)
    try:
        plan = measured.refine_plan(source, selected, stats, recorded["first"])
    finally:
        os.chdir(previous)
    if set(plan["assignments"]) != set(recorded["mutants"]):
        raise ValueError("The replay changed the original mutant identities")
    for function, split in plan["splits"].items():
        original = recorded["original_plan"]["splits"][function]
        before = original["head"] + [test for part in original["slices"] for test in part]
        before += sorted(additions.get(function, ()))
        after = split["head"] + [test for part in split["slices"] for test in part]
        if Counter(before) != Counter(after):
            raise ValueError(f"The replay changed the selected test union for {function}")
    (stats.folder / "plan.json").write_text(json.dumps(plan))
    manifest = {
        "source_head": recorded["head"],
        "engine_head": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=engine, text=True).strip(),
        "fixture_sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
        "source_test_sha256": hashes,
        "original_input_sha256": recorded["hashes"],
        "original_stats_key": original_key,
        "augmented_stats_key": key,
        "supplemental": supplemental,
        "mutants": len(plan["assignments"]),
        "plan": probe.plan_fingerprint(plan),
        "heads": {name: split["head"] for name, split in plan["splits"].items()},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return source, stats, selected, recorded


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("prepare", "probe", "merge"))
    parser.add_argument("--folder", type=Path, required=True)
    parser.add_argument("--index", type=int)
    parser.add_argument("--measure-direct-head")
    args = parser.parse_args()
    folder = args.folder.resolve()
    if args.measure_direct_head:
        if args.phase != "prepare":
            parser.error("direct measurement requires prepare")
        _measure_direct(folder, args.measure_direct_head)
    source, stats, selected, recorded = prepare(folder)
    plan = json.loads((stats.folder / "plan.json").read_text())
    count = plan["probe_shards"]
    if args.phase == "prepare":
        print((folder / "manifest.json").read_text())
        if output := os.environ.get("GITHUB_OUTPUT"):
            with Path(output).open("a") as stream:
                stream.write(f"matrix={json.dumps(list(range(count)))}\n")
        return 0
    output = folder / "output"
    output.mkdir(exist_ok=True)
    if args.phase == "probe":
        if args.index is None:
            parser.error("probe requires --index")
        previous = Path.cwd()
        os.chdir(source)
        try:
            result = probe.run_probe(source, selected, stats, (args.index, count), 1080, tuple(recorded["first"]))
        finally:
            os.chdir(previous)
        (output / f"probe-{args.index}.json").write_text(json.dumps(result) + "\n")
        print(json.dumps(result))
        return 0
    records = [json.loads(path.read_text()) for path in sorted(output.glob("probe-*.json"))]
    merged = probe.merge_probes(plan, records)
    priced = probed.probed_plan(merged, 1080)
    original_probe_seconds = max(part["seconds"] for part in recorded["probe_results"])
    original_plan = recorded["original_plan"]
    capacity = (
        original_plan["shards"] * original_plan["workers"] * (1080 - original_probe_seconds - SHARD_SETUP_SECONDS)
    )
    refusal = measured.budget_overrun(priced, 1080 - priced["probe"]["seconds"])
    report = {
        "manifest": json.loads((folder / "manifest.json").read_text()),
        "results": dict(Counter(merged["probe"]["results"].values())),
        "projected_worker_seconds": priced["estimated_worker_seconds"],
        "reference_available_worker_seconds": capacity,
        "charged_probe_seconds": priced["probe"]["seconds"],
        "budget_refusal": refusal,
        "records": records,
    }
    (output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))
    return int(bool(refusal) or priced["estimated_worker_seconds"] > capacity)


if __name__ == "__main__":
    raise SystemExit(main())
