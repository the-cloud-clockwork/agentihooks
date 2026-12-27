import argparse
import hashlib
import json
import resource
import time
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from scripts import dep_manifest
from scripts.ci_lab import expand_tests, manifests


def _batches(manifest: Mapping[str, Any], durations: Mapping[str, float], join: bool) -> list[tuple[str, ...]]:
    cut = expand_tests.batches(manifest, durations, expand_tests.BATCH_SECONDS)
    return expand_tests.joined(cut, durations, expand_tests.BATCH_SECONDS) if join else cut


def _payloads(manifest: Mapping[str, Any], batches: Sequence[tuple[str, ...]]) -> list[str]:
    return [json.dumps({"tests": {test: manifest["tests"][test] for test in batch}}) for batch in batches]


def batch_payloads(
    manifest: Mapping[str, Any], durations: Mapping[str, float] | None = None, *, join: bool = False
) -> list[str]:
    return _payloads(manifest, _batches(manifest, durations or {}, join))


def _report(stage: str, started: float, counts: Mapping[str, Any]) -> dict[str, Any]:
    report = {
        **counts,
        "stage": stage,
        "elapsed_s": time.monotonic() - started,
        "max_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024,
    }
    print(json.dumps(report), flush=True)
    return report


def replay(archive: Path, *, join: bool = False) -> dict[str, Any]:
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
    batches = _batches(manifest, {}, join)
    counts.update(batches=len(batches), members=sum(map(len, batches)))
    _report("batches", started, counts)
    payloads = _payloads(manifest, batches)
    counts["payload_characters"] = sum(map(len, payloads))
    _report("payloads", started, counts)
    digest = hashlib.sha256()
    sizes: list[int] = []
    for payload in payloads:
        encoded = payload.encode()
        sizes.append(len(encoded))
        digest.update(encoded)
    counts.update(payload_bytes=sum(sizes), max_payload_bytes=max(sizes, default=0), payload_sha256=digest.hexdigest())
    return _report("encoded", started, counts)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay complete batch payloads, excluding source fingerprints and HTTP work"
    )
    parser.add_argument("archive", type=Path)
    parser.add_argument("--join", action="store_true")
    args = parser.parse_args(argv)
    replay(args.archive, join=args.join)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
