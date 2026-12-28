import argparse
import gc
import hashlib
import json
import resource
import subprocess
import tempfile
import time
import tracemalloc
import zipfile
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import asdict
from itertools import islice
from pathlib import Path
from typing import Any

from scripts import dep_manifest
from scripts.ci_lab import expand_tests, manifest_cache, manifests, memory_trace, mutation_build, pass_times, scheduler
from scripts.ci_lab.digests import Toolchain
from scripts.ci_lab.grade_hash import grade_fields
from scripts.ci_lab.grade_state import Flags, Slot, State
from scripts.ci_lab.objects import LocalObjects, manifest_folder
from scripts.ci_lab.units import Priority
from scripts.swarm_ledger.repository import heap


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


def _queue_document(count: int, tier: Priority) -> dict[str, str]:
    name = tier.name.lower()
    slots = {
        f"{number:064x}": Slot(
            "test", f"{number:064x}", [f"tests/test_replay.py::test_{number}"], job=f"{name}:test:{number:064x}"
        )
        for number in range(count)
    }
    state = State(
        name, "replay/repository", "a" * 40, "b" * 40, int(tier), name, "c" * 40, "d" * 40, Flags(), {}, [], units=slots
    )
    return grade_fields(asdict(state))


def _unfetched(_repo: str, _commits: Sequence[str]) -> None:
    return None


def _serial_notes(
    objects: LocalObjects, folder: str, base: Mapping[str, Any], plant: tuple[int, int], count: int
) -> dict[str, int]:
    records: Mapping[str, Any] = base["tests"]
    pool = list(islice(records, plant[0]))
    width = min(175, len(pool))
    if not width or not plant[1]:
        raise ValueError("Many notes need positive test and outside path counts")
    selected: set[str] = set()
    paths: set[str] = set()
    total = 0
    for number in range(count):
        tests = sorted(pool[(number * 67 + offset) % len(pool)] for offset in range(width))
        outside = sorted(
            [f"replay/outside/{index}.py" for index in range(plant[1] - 1)] + [f"replay/group/{number % 8}.py"]
        )
        raw = json.dumps({"tests": tests, "outside": outside}).encode()
        name = f"{folder}{hashlib.sha256(raw).hexdigest()}.json"
        if not objects.write_once(name, raw):
            raise ValueError("Requested note count exceeds the distinct planted combinations")
        total += len(raw)
        selected.update(tests)
        paths.update(outside)
    return {
        "note_objects": count,
        "raw_note_count": count,
        "raw_note_bytes": total,
        "max_note_tests": width,
        "max_note_outside": plant[1],
        "planted_distinct_tests": len(selected),
        "planted_distinct_paths": len(paths),
    }


def _semantic_digest(manifest: Mapping[str, Any]) -> str:
    digest = hashlib.sha256()
    for section in ("tests", expand_tests.UNLISTED):
        for name, record in sorted(manifest.get(section, {}).items()):
            digest.update(json.dumps([section, name, record], sort_keys=True).encode())
    return digest.hexdigest()


def _many_note_retention(
    objects: LocalObjects,
    base: manifest_cache.Manifest,
    plant: tuple[int, int],
    note_count: int,
    report: Callable[[str], dict[str, Any]],
    counts: dict[str, Any],
    child: tuple[Path, str] | None,
) -> None:
    repo = "replay/repository"
    folder = f"{manifest_folder(repo)}{manifest_cache.NOTES}{base['commit']}/"
    counts.update(_serial_notes(objects, folder, base, plant, note_count))
    counts.update(
        planted_tests=plant[0],
        planted_paths=plant[1],
        planted_tests_per_note=counts["max_note_tests"],
        active_merged_results=2,
    )
    report("notes serialized")
    cache = manifest_cache.Notes()
    held = [cache(objects, base, folder) for _ in range(2)]
    counts["merged_records"] = sum(len(each["tests"]) for each in held)
    counts["merged_sha256"] = _semantic_digest(held[0])
    report("notes cached")
    stored = scheduler.StoredManifests(objects, fetch=_unfetched, search=_unfetched)
    packed = stored.packed(repo, [base["commit"]])
    if packed is None:
        raise ValueError("The replay lost its supplied manifest")
    counts["packed_note_groups"] = len(packed[1])
    counts["packed_test_references"] = sum(len(note["tests"]) for note in packed[1])
    report("notes packed")
    if child is not None:
        _child_retention(packed[0], packed[1], child, counts)
        report("child overlap")
    del cache, held, stored, packed
    gc.collect()
    heap.release()
    report("notes released")


def _child_retention(
    data: bytes, notes: Sequence[manifest_cache.Note], child: tuple[Path, str], counts: dict[str, Any]
) -> None:
    store, commit = child
    files = _files(store, commit)
    peak = memory_trace.Reading(0, 0, 0)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            mutation_build.units_apart, store, store, files, (data, list(notes)), commit, commit, mutation_build.apart
        )
        while not future.done():
            if sample := memory_trace.read():
                peak = peak.highest(sample)
            wait((future,), timeout=0.05)
        built = future.result()
    counts.update(
        child_comparison="same source commit; no changed functions",
        child_units=sum(map(len, built)),
        child_max_rss_bytes=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * 1024,
        tree_peak_bytes=peak.tree,
        peak_parent_bytes=peak.parent,
        peak_children_bytes=peak.children,
    )


def _note_retention(
    base: manifest_cache.Manifest,
    plant: tuple[int, int],
    report: Callable[[str], dict[str, Any]],
    counts: dict[str, Any],
    data: bytes,
    child: tuple[Path, str] | None,
) -> None:
    note = _planted_note(base, plant[0], [f"replay/outside/{number}.py" for number in range(plant[1])])
    counts.update(planted_tests=len(note["tests"]), planted_paths=len(note["outside"]))
    held: list[manifest_cache.Manifest] = []
    for number in range(2):
        held.append(manifest_cache.merged(base, [note]))
        report(f"note merge {number + 1}")
    counts["merged_records"] = sum(len(each["tests"]) for each in held)
    counts["merged_outside_mentions"] = sum(
        len(record.get("outside", ())) for each in held for record in each["tests"].values()
    )
    if child is not None:
        _child_retention(data, [note], child, counts)
        report("child overlap")
    del held, note
    gc.collect()
    heap.release()
    report("notes released")


def retention(
    archive: Path,
    *,
    backfill: int = 26984,
    promotion: int = 655,
    plant: tuple[int, int] = (0, 0),
    child: tuple[Path, str] | None = None,
    plant_notes: int = 0,
) -> dict[str, Any]:
    started = time.monotonic()
    with zipfile.ZipFile(archive) as packed:
        data = packed.read("packed.json")
    bases = manifest_cache.Bases()
    counts: dict[str, Any] = {
        "backfill_units": backfill,
        "promotion_units": promotion,
        "queued_units": backfill + promotion,
        "queue_source": "synthetic slots at reported cardinalities",
        "archive_bytes": archive.stat().st_size,
        "allocation_tracing": tracemalloc.is_tracing(),
    }

    def report(stage: str) -> dict[str, Any]:
        counts["traced_bytes"] = tracemalloc.get_traced_memory()[0]
        return _report(stage, started, counts)

    for revision in range(2):
        bases(
            "replay",
            str(revision),
            lambda raw=data: scheduler.UNPACK(manifest_cache.shared_values(manifests.load(raw))),
        )
        report(f"cache {revision + 1}")
    kept = bases.found["replay"]
    counts["cached_revisions"] = len(kept)
    counts["cached_tests"] = sum(len(base["tests"]) for base in kept.values())
    first, second = kept.values()
    counts["shared_revision_records"] = first["tests"] is second["tests"]
    documents = [_queue_document(backfill, Priority.BACKFILL), _queue_document(promotion, Priority.PROMOTION)]
    states = [scheduler.parse_grade(document) for document in documents]
    demand = [tuple(slot.job for slot in state.units.values()) for state in states]
    counts["demand_jobs"] = sum(map(len, demand))
    counts["grade_bytes"] = sum(
        len(key.encode()) + len(value.encode()) for row in documents for key, value in row.items()
    )
    report("queue")
    if plant_notes:
        with tempfile.TemporaryDirectory() as folder:
            objects = LocalObjects(Path(folder), durable=False)
            objects.write_once(f"{manifest_folder('replay/repository')}{first['commit']}.json", data)
            data = b""
            _many_note_retention(objects, first, plant, plant_notes, report, counts, child)
    elif plant[0] or child is not None:
        _note_retention(first, plant, report, counts, data, child)
    del documents, states, demand
    gc.collect()
    heap.release()
    report("queue released")
    del first, second, kept, bases, data
    gc.collect()
    heap.release()
    return report("cache released")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay complete lab payloads or scheduler retention")
    parser.add_argument("archive", type=Path)
    parser.add_argument("--join", action="store_true")
    parser.add_argument("--retention", action="store_true")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--backfill", type=int, default=26984)
    parser.add_argument("--promotion", type=int, default=655)
    parser.add_argument("--store", type=Path)
    parser.add_argument("--commit")
    parser.add_argument("--source-commit", action="store_true")
    parser.add_argument("--plant-tests", type=int, default=0)
    parser.add_argument("--plant-paths", type=int, default=0)
    parser.add_argument("--plant-notes", type=int, default=0)
    parser.add_argument("--limit-mib", type=int, default=0)
    args = parser.parse_args(argv)
    if min(args.plant_tests, args.plant_paths, args.plant_notes, args.limit_mib, args.backfill, args.promotion) < 0:
        parser.error("Plant counts and memory budget must be nonnegative")
    if args.plant_notes and not (args.retention and args.plant_tests and args.plant_paths):
        parser.error("Many notes require retention and positive test and outside counts")
    child: tuple[Path, str] | None = None
    if args.child:
        if not args.retention or args.store is None or args.commit is None:
            parser.error("A child replay requires --retention, --store and --commit")
        child = (args.store, args.commit)
    if args.plant_tests and args.store is None and not (args.source_commit or args.retention):
        parser.error("A planted note requires --store")
    if args.source_commit:
        with zipfile.ZipFile(args.archive) as packed:
            print(manifests.load(packed.read("packed.json"))["commit"])
        return 0
    if args.retention:
        result = retention(
            args.archive,
            backfill=args.backfill,
            promotion=args.promotion,
            plant=(args.plant_tests, args.plant_paths),
            child=child,
            plant_notes=args.plant_notes,
        )
    else:
        result = replay(
            args.archive,
            join=args.join,
            store=args.store,
            commit=args.commit,
            plant=(args.plant_tests, args.plant_paths),
        )
    peak = max(result["max_rss_bytes"], result.get("tree_peak_bytes", 0))
    return int(bool(args.limit_mib and peak > args.limit_mib * 1024 * 1024))


if __name__ == "__main__":
    raise SystemExit(main())
