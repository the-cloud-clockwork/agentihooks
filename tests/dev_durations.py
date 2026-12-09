import argparse
import hashlib
import json
import math
import statistics
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tests.duration_coverage import IncompleteDurations, collected_tests, validate_coverage

_ROOT = Path(__file__).parent.parent
CPU_DURATIONS = ".test_durations.cpu"


def _durations(path: Path) -> dict[str, float]:
    data = json.loads(path.read_text())
    if (
        not isinstance(data, dict)
        or not data
        or not all(isinstance(v, (int, float)) and math.isfinite(v) and v >= 0 for v in data.values())
    ):
        raise ValueError(f"{path.name} holds no durations")
    return data


def adopt(folder: Path, version: str) -> dict[str, float]:
    measured = folder / f".test_durations-{version}"
    return {**_durations(folder / ".test_durations"), **(_durations(measured) if measured.exists() else {})}


def _history(restored: Path, version: str, collected: list[str], repository: str) -> None:
    response = subprocess.run(
        [
            "gh",
            "api",
            f"repos/{repository}/actions/workflows/test.yml/runs?branch=dev&event=push&status=success&per_page=3",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    runs = json.loads(response.stdout)["workflow_runs"]
    if not runs:
        raise ValueError("No passed dev push run supplied queue durations")

    def download(run: dict[str, int]) -> dict[str, float]:
        folder = restored / "history" / str(run["id"])
        subprocess.run(
            [
                "gh",
                "run",
                "download",
                str(run["id"]),
                "--repo",
                repository,
                "--name",
                "durations-merged",
                "--dir",
                str(folder),
            ],
            check=True,
            capture_output=True,
            text=True,
        )
        measured = adopt(folder, version)
        fallback = statistics.median(measured.values())
        return {node: measured.get(node, fallback) for node in collected}

    with ThreadPoolExecutor(max_workers=3) as pool:
        samples = list(pool.map(download, runs))
    combined = {node: statistics.median(sample[node] for sample in samples) for node in collected}
    restored.mkdir(parents=True, exist_ok=True)
    for name in (".test_durations", f".test_durations-{version}"):
        (restored / name).write_text(json.dumps(combined, indent=4, sort_keys=True) + "\n")
    print(f"Restoring median queue durations from passed dev push runs {[run['id'] for run in runs]}")


def _adopt_cpu(restored: Path) -> None:
    source = restored / CPU_DURATIONS
    if not source.is_file():
        return
    try:
        spent = _durations(source)
    except ValueError as error:
        print(f"::warning::Refusing the restored CPU seconds: {error}")
        return
    (_ROOT / CPU_DURATIONS).write_bytes(source.read_bytes())
    print(f"Using {len(spent)} restored CPU seconds")


def _choose(version: str, restored: Path, collected: list[str]) -> None:
    committed = _ROOT / f".test_durations-{version}"
    if not committed.is_file():
        committed = _ROOT / ".test_durations"
    if (restored / ".test_durations").is_file():
        try:
            durations = adopt(restored, version)
            validate_coverage(durations, collected)
        except json.JSONDecodeError as error:
            print(f"::warning::Refusing the torn restored dev durations: {error}")
        except IncompleteDurations as error:
            print(f"Refusing the restored dev durations: {error}")
        else:
            (_ROOT / ".test_durations").write_text(json.dumps(durations, indent=4, sort_keys=True) + "\n")
            print(f"Using {len(durations)} restored dev durations")
            _adopt_cpu(restored)
            return
    try:
        validate_coverage(_durations(committed), collected)
    except IncompleteDurations:
        committed = _ROOT / ".test_durations"
        try:
            validate_coverage(_durations(committed), collected)
        except IncompleteDurations as error:
            durations = _durations(committed)
            even = dict.fromkeys(collected, statistics.median(durations.values()))
            (_ROOT / ".test_durations").write_text(json.dumps({**even, **durations}, indent=4, sort_keys=True) + "\n")
            print(f"::warning::Splitting tests without a committed duration evenly: {error}")
            return
    if committed != _ROOT / ".test_durations":
        (_ROOT / ".test_durations").write_bytes(committed.read_bytes())
    print("Using committed durations")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("version", help="the Python version whose durations this shard splits on")
    parser.add_argument("restored", type=Path, help="the folder the dev durations cache restored into")
    parser.add_argument("--hash", type=Path, help="where to write the sha256 of the durations this shard splits on")
    parser.add_argument(
        "--collected", type=Path, help="where to write the test identifiers the coverage check collected"
    )
    parser.add_argument("--collection", type=Path, help="the test identifiers already collected for this head")
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--repository")
    args = parser.parse_args(argv)
    collected = json.loads(args.collection.read_text()) if args.collection else collected_tests(_ROOT)
    if args.history:
        if not args.repository:
            parser.error("--history requires --repository")
        _history(args.restored, args.version, collected, args.repository)
    _choose(args.version, args.restored, collected)
    durations_path = _ROOT / ".test_durations"
    durations = _durations(durations_path)
    missing = set(collected).difference(durations)
    if missing:
        durations.update(dict.fromkeys(missing, statistics.median(durations.values())))
        durations_path.write_text(json.dumps(durations, indent=4, sort_keys=True) + "\n")
    if args.collected:
        args.collected.write_text(json.dumps(collected))
    if args.hash:
        args.hash.write_text(hashlib.sha256((_ROOT / ".test_durations").read_bytes()).hexdigest() + "\n")


if __name__ == "__main__":
    main()
