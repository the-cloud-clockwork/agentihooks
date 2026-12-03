"""Replay recorded mutation stats parts through collect_cached_stats and report save CPU, its split and record bytes."""

import argparse
import gzip
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any


def load_part(part_file: Path, present: set[str]) -> tuple[list[str], list[dict[str, Any]]]:
    data = json.loads(gzip.decompress(part_file.read_bytes()))
    paths, lists = data["paths"], data["lists"]
    fresh = []
    for result in data["results"]:
        dependencies = {
            node: [paths[index] for index in lists[ref] if paths[index] in present]
            for node, ref in result["dependencies"].items()
        }
        entry = {**result, "dependencies": dependencies}
        entry.setdefault("files", sorted({node.split("::")[0] for node in result["durations"]}))
        fresh.append(entry)
    files = data["files"] or sorted({node for result in fresh for node in result["durations"]})
    return files, fresh


def one(code: Path, root: Path, part_file: Path, folder: Path, split: bool) -> dict[str, Any]:
    sys.path.insert(0, str(code))
    from scripts.ci_mutation import stats_cache
    from scripts.ci_mutation.stats_dependencies import StoredStats

    tracked = subprocess.check_output(["git", "ls-files", "-z"], cwd=root, text=True).split("\0")
    files, fresh = load_part(part_file, set(filter(None, tracked)))
    spent: dict[str, float] = {}
    calls: dict[str, int] = {}

    def timed(owner: Any, name: str) -> None:
        original = getattr(owner, name, None)
        if original is None:
            return

        def wrapper(*args: Any, **kwargs: Any) -> Any:
            started = time.process_time()
            try:
                return original(*args, **kwargs)
            finally:
                spent[name] = spent.get(name, 0.0) + time.process_time() - started
                calls[name] = calls.get(name, 0) + 1

        setattr(owner, name, wrapper)

    if split:
        for name in ("test_inputs", "parsed_source", "imported_names", "discovery_inputs", "per_test_stats"):
            timed(stats_cache, name)
        for name in ("for_test", "discovery"):
            timed(stats_cache.StatsInputs, name)
        timed(StoredStats, "save")
    marks: dict[str, float] = {}

    def collect(chosen: list[str]) -> list[dict[str, Any]]:
        marks["collected"] = time.process_time()
        return fresh

    log = io.StringIO()
    started = time.process_time()
    wall = time.perf_counter()
    with redirect_stdout(log):
        stats_cache.collect_cached_stats(root, folder, {}, files, [], collect)
    ended = time.process_time()
    wall = time.perf_counter() - wall
    digest = hashlib.sha256()
    written = sorted(folder.iterdir())
    for item in written:
        digest.update(item.name.encode() + b"\0" + item.read_bytes() + b"\0")
    return {
        "paths": len(files),
        "graph_cpu": round(marks["collected"] - started, 3),
        "save_cpu": round(ended - marks["collected"], 3),
        "wall": round(wall, 3),
        "split": {name: [round(value, 3), calls[name]] for name, value in spent.items()},
        "phases": [line for line in log.getvalue().splitlines() if line.startswith("Mutation stats")],
        "files": len(written),
        "folder_sha": digest.hexdigest(),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["one", "all"])
    parser.add_argument("--code", type=Path)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--part", type=Path, action="append", default=[])
    parser.add_argument("--folder", type=Path)
    parser.add_argument("--split", action="store_true")
    parser.add_argument("--revisions", default="HEAD")
    parser.add_argument("--rounds", type=int, default=2)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    if args.mode == "one":
        print(json.dumps(one(args.code, args.root.resolve(), args.part[0], args.folder, args.split)))
        return 0
    args.report.mkdir(parents=True, exist_ok=True)
    codes = {}
    for revision in args.revisions.split():
        sha = subprocess.check_output(["git", "rev-parse", revision], cwd=args.root, text=True).strip()
        code = Path(tempfile.mkdtemp(prefix=f"code-{sha[:10]}-"))
        subprocess.run(["git", "worktree", "add", "--detach", str(code), sha], cwd=args.root, check=True)
        codes[sha] = code
    runs = []
    plan = [(part, sha, False) for _ in range(args.rounds) for part in args.part for sha in codes]
    plan += [(part, sha, True) for part in args.part for sha in codes]
    for index, (part, sha, split) in enumerate(plan):
        folder = Path(tempfile.mkdtemp(prefix="records-"))
        command = [sys.executable, "-I", __file__, "one", "--code", str(codes[sha]), "--root", str(args.root)]
        command += ["--part", str(part), "--folder", str(folder)] + (["--split"] if split else [])
        completed = subprocess.run(command, capture_output=True, text=True)
        if completed.returncode:
            print(completed.stdout[-4000:], completed.stderr[-4000:], flush=True)
            raise SystemExit(completed.returncode)
        run = {"index": index, "part": part.name, "revision": sha, "split": split}
        run.update(json.loads(completed.stdout.splitlines()[-1]))
        runs.append(run)
        print(json.dumps(run), flush=True)
        shutil.rmtree(folder)
    identical = {
        part.name: sorted({run["folder_sha"] for run in runs if run["part"] == part.name}) for part in args.part
    }
    summary = {"runs": runs, "record_digests_per_part": identical}
    (args.report / "replay.json").write_text(json.dumps(summary, indent=1))
    print(json.dumps({"record_digests_per_part": identical}), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
