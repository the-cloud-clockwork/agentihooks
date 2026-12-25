import hashlib
import json
import os
import shutil
import sys
import zipfile
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

KINDS = ("durations", "flakes", "coverage")


def same_inputs(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    required = {"workflow", "day"}
    current = {
        **current,
        "inputs": {key: value for key, value in current["inputs"].items() if key not in {"base", "grader"}},
    }
    earlier = {
        **earlier,
        "inputs": {key: value for key, value in earlier["inputs"].items() if key not in {"base", "grader"}},
    }
    return (
        earlier["tree"] == current["tree"]
        and required <= current["inputs"].keys()
        and required <= earlier["inputs"].keys()
        and earlier["inputs"] == current["inputs"]
        and earlier["reused"] is False
    )


def plan_digests(folder: Path) -> dict[str, str]:
    return {
        "plan": hashlib.sha256((folder / "queue-plan.txt").read_bytes()).hexdigest(),
        "durations": (folder / "durations.sha256").read_text().strip(),
        "collected": hashlib.sha256((folder / "collected.json").read_bytes()).hexdigest(),
    }


def passed_legs(folder: Path) -> list[int]:
    lines = (folder / "split" / "queue-plan.txt").read_text().splitlines()
    plans = [line.removeprefix("queue_312=") for line in lines if line.startswith("queue_312=")]
    rows: list[dict[str, Any]] = [row for plan in plans for row in json.loads(f"[{plan}]")]
    shards = sorted({row["shard"] for row in rows})
    by_name: dict[str, list[dict[str, Any]]] = {}
    for line in (folder / "jobs.jsonl").read_text().splitlines():
        if line.strip():
            job: dict[str, Any] = json.loads(line)
            by_name.setdefault(job["name"], []).append(job)
    artifacts: list[dict[str, Any]] = [
        json.loads(line) for line in (folder / "artifacts.jsonl").read_text().splitlines() if line.strip()
    ]
    passed: list[int] = []
    for leg in shards:
        matches = by_name.get(f"unit (3.12, {leg})", [])
        if len(matches) != 1 or matches[0]["conclusion"] != "success":
            continue
        started = matches[0]["started_at"]
        if all(
            sum(
                1
                for item in artifacts
                if item["name"] == f"{kind}-3.12-{leg}" and not item["expired"] and item["created_at"] >= started
            )
            == 1
            for kind in KINDS
        ):
            passed.append(leg)
    return passed


def _record(evidence: Path, run: dict[str, Any]) -> dict[str, Any]:
    from scripts import ci_reuse

    folder = evidence / str(run["id"])
    record = ci_reuse._proof(folder / "proof.zip")  # pyright: ignore[reportPrivateUsage]
    jobs = ci_reuse._lines(folder / "jobs.jsonl")  # pyright: ignore[reportPrivateUsage]
    producer = "reuse"
    if run["event"] == "merge_group" and not any(
        job["name"] == "reuse" and job["conclusion"] == "success" for job in jobs
    ):
        producer = (
            "select" if any(job["name"] == "select" and job["conclusion"] == "success" for job in jobs) else "durations"
        )
    if not ci_reuse._authenticated(folder, record, jobs, producer=producer):  # pyright: ignore[reportPrivateUsage]
        raise ValueError("unauthenticated provenance")
    expected = {"version": 1, "run": run["id"], "attempt": run["run_attempt"], "event": run["event"]}
    if any(record.get(key) != value for key, value in expected.items()):
        raise ValueError("provenance does not describe this attempt")
    if record["inputs"]["day"] != datetime.now(UTC).date().isoformat():
        raise ValueError("dependency day changed")
    return record


def _offer(evidence: Path, current: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    record = _record(evidence, candidate)
    if not same_inputs(current, record):
        return {}
    folder = evidence / str(candidate["id"])
    legs = passed_legs(folder)
    if not legs:
        return {}
    for name in ("split.zip", "collected.zip"):
        with zipfile.ZipFile(folder / name) as archive:
            archive.extractall(folder / "split")
    with zipfile.ZipFile(folder / "dev-durations.zip") as archive:
        archive.extractall(folder / "dev-durations")
    return {
        "run": candidate["id"],
        "legs": legs,
        "digests": plan_digests(folder / "split"),
        "source": record,
        "current": current,
    }


def choose(evidence: Path, current: dict[str, Any], run: int) -> dict[str, Any]:
    from scripts import ci_reuse

    try:
        runs: list[dict[str, Any]] = json.loads((evidence / "runs.json").read_text())["workflow_runs"]
    except ci_reuse.UNUSABLE + (TypeError,):
        return {}
    for candidate in sorted(runs, key=lambda item: item["id"], reverse=True):
        if not (
            candidate["id"] < run
            and candidate.get("status") == "completed"
            and candidate.get("event") == "merge_group"
            and candidate.get("path") == ".github/workflows/test.yml"
        ):
            continue
        try:
            offer = _offer(evidence, current, candidate)
        except ci_reuse.UNUSABLE + (OSError, TypeError, AttributeError, KeyError, zipfile.BadZipFile) as exc:
            print(f"No requeue reuse from run {candidate['id']}: {exc}")
            continue
        if offer:
            return offer
    return {}


def confirmed(selection: dict[str, Any], root: Path) -> dict[str, Any]:
    if not selection or plan_digests(root) != selection["digests"]:
        return {}
    return selection


def adopt_leg(restored: Path, leg: int, root: Path) -> bool:
    folders = {kind: restored / f"{kind}-3.12-{leg}" for kind in KINDS}
    if any(not folder.is_dir() for folder in folders.values()):
        return False
    if not (folders["durations"] / "durations.json").is_file():
        return False
    durations_hash = folders["durations"] / "durations.sha256"
    if not durations_hash.is_file() or durations_hash.read_text() != (root / "durations.sha256").read_text():
        return False
    if not (folders["coverage"] / ".coverage").is_file():
        return False
    if not (folders["flakes"] / "flakes.jsonl").is_file():
        return False
    for folder in folders.values():
        shutil.copytree(folder, root, dirs_exist_ok=True)
    return True


def _select(evidence: str, record: str, run: str, out: str) -> dict[str, str]:
    current = json.loads(Path(record).read_text())
    selection = choose(Path(evidence), current, int(run))
    (Path(out) / "requeue.json").write_text(json.dumps(selection))
    if selection:
        shutil.copytree(Path(evidence) / str(selection["run"]) / "dev-durations", Path(out) / "dev-durations")
    return {"run": str(selection["run"]) if selection else ""}


def _plan(selection: str, root: str) -> dict[str, str]:
    path = Path(selection)
    found = confirmed(json.loads(path.read_text()), Path(root)) if path.is_file() else {}
    return {"run": str(found["run"]) if found else "", "legs": json.dumps(found.get("legs", []))}


def _adopt(leg: str, restored: str, root: str) -> dict[str, str]:
    complete = adopt_leg(Path(restored), int(leg), Path(root))
    return {"complete": "true" if complete else "false"}


COMMANDS: dict[str, Callable[..., dict[str, str]]] = {"select": _select, "plan": _plan, "adopt": _adopt}


def main(argv: list[str] | None = None) -> int:
    command, *values = sys.argv[1:] if argv is None else argv
    outputs = COMMANDS[command](*values)
    if destination := os.environ.get("GITHUB_OUTPUT"):
        with Path(destination).open("a") as output:
            output.write("".join(f"{key}={value}\n" for key, value in outputs.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
