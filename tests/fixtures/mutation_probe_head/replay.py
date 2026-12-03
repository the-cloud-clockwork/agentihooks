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
    args = parser.parse_args()
    folder = args.folder.resolve()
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
