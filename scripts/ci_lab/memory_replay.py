import argparse
import hashlib
import json
import resource
import subprocess
import time
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from itertools import islice
from pathlib import Path
from typing import Any

from scripts import dep_manifest
from scripts.ci_lab import expand_tests, manifest_cache, manifests, memory_trace, mutation_build, pass_times
from scripts.ci_lab.digests import Toolchain


def _batches(manifest: Mapping[str, Any], durations: Mapping[str, float], join: bool) -> list[tuple[str, ...]]:
    cut = expand_tests.batches(manifest, durations, expand_tests.BATCH_SECONDS)
    return expand_tests.joined(cut, durations, expand_tests.BATCH_SECONDS) if join else cut


def batch_payloads(manifest: Mapping[str, Any], batches: Sequence[tuple[str, ...]]) -> list[str]:
    return [json.dumps({"tests": {test: manifest["tests"][test] for test in batch}}) for batch in batches]


def _report(stage: str, started: float, counts: Mapping[str, Any]) -> dict[str, Any]:
    report = {
        **counts,
        "stage": stage,
        "elapsed_s": time.monotonic() - started,
        "max_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
        "rss_bytes": held.parent if (held := memory_trace.read()) is not None else None,
    }
    print(json.dumps(report), flush=True)
    return report


def _files(store: Path, commit: str) -> dict[str, str]:
    listing = subprocess.check_output(["git", "-C", str(store), "ls-tree", "-r", "-z", commit], text=True)
    files: dict[str, str] = {}
    for entry in filter(None, listing.split("\0")):
        meta, path = entry.split("\t", 1)
        files[path] = meta.split()[2]
    return files


def _planted_note(manifest: Mapping[str, Any], count: int, paths: Sequence[str]) -> dict[str, list[str]]:
    tests: Mapping[str, Any] = manifest["tests"]
    return {"tests": list(islice(tests, count)), "outside": list(paths)}


def planted(manifest: Mapping[str, Any], count: int, paths: Sequence[str]) -> dict[str, Any]:
    note = _planted_note(manifest, count, paths)
    return manifest_cache.merged(dict(manifest), [note])


def _full_payloads(
    manifest: Mapping[str, Any], store: Path, commit: str, join: bool, plant: tuple[int, int]
) -> tuple[Iterable[str], dict[str, Any]]:
    files = _files(store, commit)
    tree = mutation_build.contents(store, files)
    former = _files(store, manifest["commit"])
    durations = json.loads(tree.get(".test_durations", b"{}"))
    toolchain = Toolchain("3.12", {}, "", "", "archive-replay", {})
    paths = sorted(files)[: plant[1]] if plant[0] else []
    note = _planted_note(manifest, plant[0], paths)
    summary = memory_trace.NoteStats(
        manifest["commit"],
        int(bool(note["tests"])),
        len(json.dumps(note).encode()) if note["tests"] else 0,
        len(paths),
        len(note["tests"]),
    )
    with pass_times.counted("full unit expansion") as measured:
        memory_trace.note(summary)
        with pass_times.part("planted note"):
            manifest = planted(manifest, plant[0], paths)
        units = expand_tests.units(manifest, tree, files, durations, toolchain, former, join=join)
    peaks = {} if measured.memory is None else measured.memory.parts
    return (unit.manifest for unit in units), {
        "source_commit": commit,
        "source_files": len(files),
        "source_bytes": sum(map(len, tree.values())),
        "batches": len(units),
        "members": sum(len(unit.members) for unit in units),
        "planted_tests": summary.max_tests,
        "planted_paths": summary.max_outside,
        "planted_note_bytes": summary.total_bytes,
        "steps": {name: sum(took) for name, took in measured.items()},
        "step_peak_rss_bytes": {name: peak.parent if peak is not None else None for name, peak in peaks.items()},
    }


def replay(
    archive: Path,
    *,
    join: bool = False,
    store: Path | None = None,
    commit: str | None = None,
    plant: tuple[int, int] = (0, 0),
) -> dict[str, Any]:
    started = time.monotonic()
    with zipfile.ZipFile(archive) as packed:
        data = packed.read("packed.json")
    counts: dict[str, Any] = {"archive_bytes": archive.stat().st_size, "packed_bytes": len(data)}
    _report("archive", started, counts)
    parsed = manifests.load(data)
    counts.update(commit=parsed["commit"], tests=len(parsed["tests"]), source_units=len(parsed["units"]))
    _report("parsed", started, counts)
    manifest = dep_manifest.unpack(parsed)
    counts["unit_mentions"] = sum(len(record["units"]) for record in manifest["tests"].values())
    _report("unpacked", started, counts)
    payloads: Iterable[str]
    if store is None:
        batches = _batches(manifest, {}, join)
        counts.update(batches=len(batches), members=sum(map(len, batches)))
        _report("batches", started, counts)
        payloads = batch_payloads(manifest, batches)
    else:
        payloads, expanded = _full_payloads(manifest, store, commit or manifest["commit"], join, plant)
        counts.update(expanded)
        _report("units", started, counts)
    digest = hashlib.sha256()
    sizes: list[int] = []
    characters = 0
    for payload in payloads:
        characters += len(payload)
        encoded = payload.encode()
        sizes.append(len(encoded))
        digest.update(encoded)
    counts["payload_characters"] = characters
    _report("payloads", started, counts)
    counts.update(payload_bytes=sum(sizes), max_payload_bytes=max(sizes, default=0), payload_sha256=digest.hexdigest())
    return _report("encoded", started, counts)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay batch payloads or full test unit expansion against exact source"
    )
    parser.add_argument("archive", type=Path)
    parser.add_argument("--join", action="store_true")
    parser.add_argument("--store", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--source-commit", action="store_true")
    parser.add_argument("--plant-tests", type=int, default=0)
    parser.add_argument("--plant-paths", type=int, default=0)
    parser.add_argument("--limit-mib", type=int, default=0)
    args = parser.parse_args(argv)
    if args.plant_tests < 0 or args.plant_paths < 0 or args.limit_mib < 0:
        parser.error("Plant counts and memory budget must be nonnegative")
    if args.plant_tests and args.store is None and not args.source_commit:
        parser.error("A planted note requires --store")
    if args.source_commit:
        with zipfile.ZipFile(args.archive) as packed:
            print(manifests.load(packed.read("packed.json"))["commit"])
        return 0
    result = replay(
        args.archive, join=args.join, store=args.store, commit=args.commit, plant=(args.plant_tests, args.plant_paths)
    )
    return int(bool(args.limit_mib and result["max_rss_bytes"] > args.limit_mib * 1024 * 1024))


if __name__ == "__main__":
    raise SystemExit(main())
