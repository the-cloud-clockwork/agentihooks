import argparse
import hashlib
import json
import os
import shutil
import zipfile
from pathlib import Path
from typing import Any, cast

from scripts import ci_dev_reuse, ci_reuse

KINDS = ("durations", "flakes", "coverage")


def same_inputs(current: dict[str, Any], earlier: dict[str, Any]) -> bool:
    return earlier["tree"] == current["tree"] and earlier["inputs"] == current["inputs"] and earlier["reused"] is False


def plan_digests(folder: Path) -> dict[str, str]:
    return {
        "plan": hashlib.sha256((folder / "queue-plan.txt").read_bytes()).hexdigest(),
        "durations": (folder / "durations.sha256").read_text().strip(),
        "collected": hashlib.sha256((folder / "collected.json").read_bytes()).hexdigest(),
    }


def passed_legs(folder: Path) -> list[int]:
    lines = (folder / "split" / "queue-plan.txt").read_text().splitlines()
    plans = [line.partition("=")[2] for line in lines if line.startswith("queue_312=")]
    rows = [cast(dict[str, Any], row) for plan in plans for row in cast(list[Any], json.loads(f"[{plan}]"))]
    shards = sorted({cast(int, row["shard"]) for row in rows})
    by_name: dict[str, list[dict[str, Any]]] = {}
    for line in (folder / "jobs.jsonl").read_text().splitlines():
        if line.strip():
            job = cast(dict[str, Any], json.loads(line))
            by_name.setdefault(cast(str, job["name"]), []).append(job)
    artifacts = [
        cast(dict[str, Any], json.loads(line))
        for line in (folder / "artifacts.jsonl").read_text().splitlines()
        if line.strip()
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


def _offer(evidence: Path, current: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    record = ci_dev_reuse._record(evidence, candidate)  # pyright: ignore[reportPrivateUsage]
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
    return {"run": candidate["id"], "legs": legs, "digests": plan_digests(folder / "split")}


def choose(evidence: Path, current: dict[str, Any], run: int) -> dict[str, Any]:
    try:
        runs = cast(list[Any], json.loads((evidence / "runs.json").read_text())["workflow_runs"])
    except ci_reuse.UNUSABLE + (TypeError,):
        return {}
    listed = [cast(dict[str, Any], item) for item in runs if isinstance(item, dict)]
    for candidate in sorted(listed, key=lambda item: cast(int, item["id"]), reverse=True):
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    select = sub.add_parser("select")
    select.add_argument("--evidence", type=Path, required=True)
    select.add_argument("--record", type=Path, required=True)
    select.add_argument("--run", type=int, required=True)
    select.add_argument("--out", type=Path, required=True)

    plan = sub.add_parser("plan")
    plan.add_argument("--selection", type=Path, required=True)
    plan.add_argument("--root", type=Path, required=True)

    adopt = sub.add_parser("adopt")
    adopt.add_argument("--leg", type=int, required=True)
    adopt.add_argument("--restored", type=Path, required=True)
    adopt.add_argument("--root", type=Path, required=True)

    args = parser.parse_args(argv)
    outputs: dict[str, str] = {}
    if args.command == "select":
        current = json.loads(args.record.read_text())
        selection = choose(args.evidence, current, args.run)
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "requeue.json").write_text(json.dumps(selection))
        if selection:
            shutil.copytree(
                args.evidence / str(selection["run"]) / "dev-durations", args.out / "dev-durations", dirs_exist_ok=True
            )
        outputs["run"] = str(selection["run"]) if selection else ""
    elif args.command == "plan":
        selection = confirmed(json.loads(args.selection.read_text()), args.root) if args.selection.is_file() else {}
        outputs["run"] = str(selection["run"]) if selection else ""
        outputs["legs"] = json.dumps(selection.get("legs", []))
    else:
        outputs["complete"] = "true" if adopt_leg(args.restored, args.leg, args.root) else "false"
    if destination := os.environ.get("GITHUB_OUTPUT"):
        with Path(destination).open("a") as output:
            output.write("".join(f"{key}={value}\n" for key, value in outputs.items()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
