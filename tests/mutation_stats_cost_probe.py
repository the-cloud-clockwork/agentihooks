import argparse
import contextlib
import io
import json
import os
import runpy
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import yaml


def git(root: Path, *arguments: str) -> str:
    return subprocess.check_output(["git", *arguments], cwd=root, text=True).strip()


def cache_records(folder: Path) -> dict[str, Any]:
    return {
        path.name: json.loads(path.read_text()) if path.suffix == ".json" else path.read_text()
        for path in sorted(folder.iterdir())
        if path.is_file()
    }


def save(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(args.engine.resolve()))
    from scripts.ci_mutation.scope import discover_changes
    from scripts.ci_mutation.stats_cache import collect_cached_stats

    root = args.root.resolve()
    changes = {path: sorted(lines) for path, lines in discover_changes(root, [args.base], "HEAD").items()}
    part = json.loads(args.part.read_text())
    records = part["results"]
    files = sorted({node for record in records for node in record["durations"]})
    args.output.mkdir(parents=True)
    cache = args.output / "cache"

    def collect(missing: list[str]) -> list[dict[str, Any]]:
        assert missing == files
        return records

    started = time.monotonic()
    results = collect_cached_stats(root, cache, changes, files, [], collect)
    report = {
        "part": part["part"],
        "files": files,
        "results": results,
        "records": cache_records(cache),
        "seconds": time.monotonic() - started,
    }
    (args.output / "result.json").write_text(json.dumps(report, sort_keys=True))
    print(json.dumps({"part": part["part"], "selected_nodes": len(files), "records": len(report["records"])}))


def count_parses(args: argparse.Namespace) -> None:
    import ast
    from collections import Counter
    from unittest.mock import patch

    sys.path.insert(0, str(args.engine.resolve()))
    from scripts.ci_mutation import scope, stats_cache

    root = args.root.resolve()
    known = set(git(root, "ls-files", "*.py").splitlines())
    counts = Counter()
    unknown = Counter()
    original_parse = ast.parse
    original_collect = stats_cache.collect_cached_stats

    def counted(source: str | bytes, *pos: Any, **kw: Any) -> ast.AST:
        frame = sys._getframe(1)
        path = None
        while frame is not None and path is None:
            for name in ("current", "source"):
                value = frame.f_locals.get(name)
                if isinstance(value, str) and value in known:
                    path = value
                    break
            frame = frame.f_back
        if path is None:
            unknown[kw.get("filename", "<unknown>")] += 1
        else:
            counts[path] += 1
        return original_parse(source, *pos, **kw)

    def collected(*pos: Any, **kw: Any) -> list[dict[str, Any]]:
        scope.imported_names.cache_clear()
        scope.module_facts.cache_clear()
        with patch.object(ast, "parse", counted):
            return original_collect(*pos, **kw)

    with patch.object(stats_cache, "collect_cached_stats", collected):
        save(args)
    report = {
        "parses": dict(sorted(counts.items())),
        "files": len(counts),
        "total": sum(counts.values()),
        "distribution": dict(sorted(Counter(counts.values()).items())),
        "unknown": dict(unknown),
    }
    (args.output / "parses.json").write_text(json.dumps(report, sort_keys=True))
    print(json.dumps({key: value for key, value in report.items() if key != "parses"}))


def inline(args: argparse.Namespace) -> None:
    root = args.root.resolve()
    state = root / ".probe-state.json"
    cache = root / ".mutation-stats-cache"
    if args.stage == "prepare":
        base = git(root, "rev-parse", "HEAD")
        source = root / "scripts/hive/machine.py"
        original = source.read_text()
        assert original.count("if port not in (None, 22)") == 1
        source.write_text(original.replace("if port not in (None, 22)", "if port not in {None, 22}"))
        git(root, "config", "user.name", "CI proof")
        git(root, "config", "user.email", "proof@example.invalid")
        git(root, "add", "scripts/hive/machine.py")
        git(root, "commit", "-m", "Retain one inline mutation sample")
        selection = {"scripts/hive/machine.py": ["tests/hive/test_machine_names.py"]}
        (root / ".mutation-selection.json").write_text(json.dumps(selection))
        (root / ".mutation-plan.json").write_text(json.dumps({"shards": 1, "stats_parts": 1}))
        cache.mkdir(exist_ok=True)
        for path in cache.iterdir():
            if path.is_file():
                os.utime(path, (1, 1))
        stats = root / ".mutation-stats"
        stats.mkdir()
        (stats / "collected-0").touch()
        state.write_text(json.dumps({"base": base, "cache": cache_records(cache)}))
        return
    data = json.loads(state.read_text())
    environment = {
        **os.environ,
        "PYTHONPATH": str(root),
        "PYTHONUNBUFFERED": "1",
        "MUTATION_STATS_CACHE": str(cache),
        "MUTATION_SHARD_CPU_QUOTA": "3",
    }
    if args.stage in ("stats", "shard"):
        command = [
            sys.executable,
            "-m",
            "scripts.ci_mutation",
            "--bases",
            f"{data['base']},{data['base']}",
            "--budget",
            "180",
            "--output",
            f".probe-{args.stage}",
            "--stats",
            ".mutation-stats",
        ]
        if args.stage == "stats":
            command += ["--stats-part", "0", "--stats-parts", "1"]
        subprocess.run(command, cwd=root, env=environment, check=True)
        return
    assert args.stage == "probe"
    assert cache_records(cache) == data["cache"]
    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["mutation-plan"]["steps"]
    probe = next(step for step in steps if step.get("name") == "Keep only the test stats the parts wrote")
    output = root / ".probe-fresh-output"
    output.touch()
    subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", probe["run"]],
        cwd=root,
        env={**environment, "GITHUB_OUTPUT": str(output)},
        check=True,
    )
    save_step = next(step for step in steps if step.get("name") == "Save the merged test stats")
    eligible = "steps.fresh-stats.outputs.found" not in save_step["if"] or output.read_text() == "found=true\n"
    report = {"cache_unchanged": True, "save": eligible, "fresh_output": output.read_text()}
    (root / ".probe-inline.json").write_text(json.dumps(report))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as stream:
        stream.write(f"save={str(eligible).lower()}\n")
    print(json.dumps(report))


def phases(args: argparse.Namespace) -> None:
    sys.path.insert(0, str(args.engine.resolve()))
    from scripts.ci_mutation import __main__ as entry
    from scripts.ci_mutation import stats_cache

    consumer = runpy.run_path(str(args.consumer))
    clock = [20.0]
    discovery_seconds = [7.0]

    def discover(root: Path, bases: list[str] | str, head: str) -> dict[str, set[int]]:
        clock[0] += discovery_seconds[0]
        return {}

    captures = []
    with (
        TemporaryDirectory() as folder,
        patch.object(entry.Path, "cwd", return_value=Path(folder)),
        patch.object(entry, "STARTED", 10.0),
        patch.object(entry, "monotonic", side_effect=lambda: clock[0]),
        patch.object(stats_cache, "time", SimpleNamespace(monotonic=lambda: clock[0])),
        patch.object(entry, "discover_changes", side_effect=discover),
        patch.object(entry, "run_gate", return_value={"failed": False}),
        patch.object(entry, "inline_stats", return_value=False),
        patch.object(entry.subprocess, "run", return_value=SimpleNamespace(stdout="head\n")),
        patch.dict(os.environ, {"MUTATION_STATS_CACHE": "", "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}),
    ):
        for part, started, discovery in ((0, 20.0, 7.0), (1, 24.0, 6.0), (None, 109.0, 5.0)):
            clock[0] = started
            discovery_seconds[0] = discovery
            arguments = ["gate", "--stats", str(Path(folder) / "stats")]
            if part is not None:
                arguments += ["--stats-part", str(part), "--stats-parts", "2"]
            output = io.StringIO()
            with patch.object(sys, "argv", arguments), contextlib.redirect_stdout(output):
                assert entry.main() == 0
            captures.append(output.getvalue())
    log = "".join(captures)
    phases = consumer["phase_seconds"](log, "inline")
    assert phases == {"gate startup": 14.0, "change discovery": 7.0}, phases
    assert consumer["phase_seconds"](captures[0], "matrix") == {"gate startup": 10.0, "change discovery": 7.0}
    assert log.count("Mutation shard startup: 99.00 s") == 1
    fault = log.replace("Mutation shard startup:", "Mutation stats phase: gate startup")
    fault_phases = consumer["phase_seconds"](fault, "inline")
    assert fault_phases["gate startup"] == 99.0, fault_phases
    print(
        json.dumps(
            {"actual_mixed_log": log, "parallel_collection_phases": phases, "wrong_prefix_control": fault_phases},
            indent=2,
        )
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["save", "count", "inline", "phases"])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--engine", type=Path)
    parser.add_argument("--consumer", type=Path)
    parser.add_argument("--base", default="c16fa6642daecdb164f1f79d4e30386573426794")
    parser.add_argument("--part", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--stage", choices=["prepare", "stats", "shard", "probe"])
    args = parser.parse_args()
    {"save": save, "count": count_parses, "inline": inline, "phases": phases}[args.mode](args)


if __name__ == "__main__":
    main()
