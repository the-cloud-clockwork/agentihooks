"""Profile the mutation statistics collector with and without coverage, interleaved.

Diffcheck probe for the browser stats coverage cost task. Each run prepares a fresh mutation
workspace and runs one collector part through tests/stats_coverage_driver.py; the modes rotate
in alternating order every round on the same runner.
"""

import contextlib
import importlib.util
import json
import os
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path
from typing import Any

from scripts.ci_mutation.runner import prepare_workspace

MODES = ("cov", "nocov", "cov-onecontext", "cov-nocontext")


def stamp(message: str) -> None:
    print(f"{time.strftime('%H:%M:%SZ', time.gmtime())} {message}", flush=True)


def schedule(rounds: int) -> list[tuple[int, str, str]]:
    runs = []
    for number in range(rounds):
        order = MODES if number % 2 == 0 else tuple(reversed(MODES))
        runs.extend((number, mode, "plain") for mode in order)
    if shutil.which("py-spy"):
        runs.extend([(rounds, "nocov", "pyspy"), (rounds, "cov", "pyspy")])
    if importlib.util.find_spec("yappi") is None:
        return runs
    return [*runs, (rounds, "cov", "yappi"), (rounds, "nocov", "yappi")]


def one_run(root: Path, report: Path, driver: Path, index: int, run: tuple[int, str, str], spec: dict) -> dict:
    number, mode, kind = run
    base = root / ".stats-probe"
    base.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"{index}-", dir=base))
    out = report / f"run-{index:02d}-{mode}-{kind}"
    out.mkdir(parents=True)
    started = time.monotonic()
    prepare_workspace(root, work, spec["paths"], spec["tests"])
    selection = work / "changed-lines.json"
    selection.write_text(
        json.dumps(
            {
                path: {"lines": list(range(1, len((root / path).read_text().splitlines()) + 1)), "tests": spec["tests"]}
                for path in spec["paths"]
            }
        )
    )
    prepared = time.monotonic() - started
    env = {
        **os.environ,
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PROBE_MODE": mode,
        "PROBE_KIND": kind,
        "PROBE_OUT": str(out),
    }
    cache = base / f"cache-{index}"
    if mode == "nocov":
        env.pop("MUTATION_STATS_CACHE", None)
        env.pop("MUTATION_STATS_ROOT", None)
    else:
        env["MUTATION_STATS_CACHE"] = str(cache)
        env["MUTATION_STATS_ROOT"] = str(root)
    command = [
        sys.executable,
        str(driver),
        str(selection),
        "0",
        "1",
        "collect",
        str(out / "part-0.json"),
        "probe",
        "0",
        "1",
    ]
    if kind == "pyspy":
        sampled = out / "pyspy.txt"
        command = [
            "py-spy",
            "record",
            "--native",
            "--subprocesses",
            "--rate",
            "200",
            "--format",
            "raw",
            "--output",
            str(sampled),
            "--",
            *command,
        ]
    stamp(f"run {index} round {number} {mode} {kind}: start")
    started = time.monotonic()
    with (out / "run.log").open("w") as log:
        process = subprocess.Popen(
            command, cwd=work, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            status = process.wait(timeout=900)
        except subprocess.TimeoutExpired:
            status = None
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    wall = time.monotonic() - started
    result: dict[str, Any] = {"index": index, "round": number, "mode": mode, "kind": kind, "status": status}
    result.update(prepare_seconds=prepared, run_wall=wall)
    probe = out / "probe.json"
    if probe.is_file():
        result["probe"] = json.loads(probe.read_text())
    stats = work / "stats-0.json"
    if stats.is_file():
        collected = json.loads(stats.read_text())
        result["collected"] = {key: collected.get(key) for key in ("status", "cpu")}
        result["tests_count"] = len(collected.get("durations") or {})
        (out / "stats-0.json").write_text(json.dumps(collected, sort_keys=True))
    if kind == "pyspy":
        result["pyspy"] = pyspy_summary(
            out / "pyspy.txt", (out / "child.pid").read_text().strip() if (out / "child.pid").is_file() else ""
        )
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(cache, ignore_errors=True)
    cpu = result.get("probe", {}).get("cpu")
    stamp(f"run {index} round {number} {mode} {kind}: status {status}, collector cpu {cpu}, wall {wall:.1f} s")
    return result


def pyspy_summary(path: Path, pid: str) -> dict[str, Any]:
    if not path.is_file():
        return {"error": "no py-spy output"}
    inclusive: Counter = Counter()
    own: Counter = Counter()
    total = 0
    for line in path.read_text(errors="replace").splitlines():
        stack, _, count = line.rpartition(" ")
        if not count.isdigit():
            continue
        frames = stack.split(";")
        if pid and not frames[0].startswith(f"process {pid}:"):
            continue
        samples = int(count)
        total += samples
        names = [frame.split(" (")[0] for frame in frames[1:]]
        for name in set(names):
            inclusive[name] += samples
        if names:
            own[names[-1]] += samples
    rate = 200.0
    return {
        "child_samples": total,
        "child_seconds": total / rate,
        "top_inclusive": [[name, count / rate] for name, count in inclusive.most_common(60)],
        "top_self": [[name, count / rate] for name, count in own.most_common(60)],
    }


def spread(values: list[float]) -> dict[str, Any]:
    if not values:
        return {}
    return {
        "n": len(values),
        "mean": statistics.fmean(values),
        "min": min(values),
        "max": max(values),
        "values": values,
    }


def summarize(runs: list[dict], report: Path) -> dict[str, Any]:
    plain = [run for run in runs if run["kind"] == "plain" and run.get("probe", {}).get("cpu") is not None]
    summary: dict[str, Any] = {"modes": {}, "deltas": {}, "functions": {}, "identity": {}}
    for mode in MODES:
        chosen = [run for run in plain if run["mode"] == mode]
        summary["modes"][mode] = {
            "collector_cpu": spread([run["probe"]["cpu"] for run in chosen]),
            "test_run_process_cpu": spread([run["probe"]["phases"].get("test_run_process_cpu", 0.0) for run in chosen]),
            "dependencies_process_cpu": spread(
                [run["probe"]["phases"].get("dependencies_process_cpu", 0.0) for run in chosen]
            ),
            "main_thread_cpu": spread([run["probe"]["child_main_thread_cpu"] for run in chosen]),
            "wrapped_outer_cpu": spread([run["probe"].get("wrapped_outer_cpu", 0.0) for run in chosen]),
            "tests": sorted({run.get("tests_count") for run in chosen}, key=str),
            "statuses": [run["probe"].get("status") for run in chosen],
        }
        names: dict[str, list[float]] = {}
        for run in chosen:
            for name, row in run["probe"].get("functions", {}).items():
                names.setdefault(name, []).append(row["cpu"])
        ranked: list[tuple[str, float, int]] = [
            (name, statistics.fmean(values), len(values)) for name, values in names.items()
        ]
        summary["functions"][mode] = sorted(ranked, key=lambda row: -row[1])
    rounds = sorted({run["round"] for run in plain})
    for mode in MODES[2:] + MODES[:1]:
        pairs = []
        for number in rounds:
            left = [run["probe"]["cpu"] for run in plain if run["round"] == number and run["mode"] == mode]
            right = [run["probe"]["cpu"] for run in plain if run["round"] == number and run["mode"] == "nocov"]
            if left and right:
                pairs.append(left[0] - right[0])
        summary["deltas"][f"{mode} minus nocov"] = spread(pairs)
    dependencies = {}
    tests_maps = {}
    for run in plain:
        stats = report / f"run-{run['index']:02d}-{run['mode']}-{run['kind']}" / "stats-0.json"
        if stats.is_file():
            collected = json.loads(stats.read_text())
            tests_maps[run["index"]] = collected.get("tests")
            if run["mode"] != "nocov":
                dependencies[run["index"]] = (run["mode"], collected.get("dependencies"))
    reference = next((index for index, (mode, _) in sorted(dependencies.items()) if mode == "cov"), None)
    if reference is not None:
        base = dependencies[reference][1]
        summary["identity"]["dependencies_reference_run"] = reference
        summary["identity"]["dependencies_equal"] = {
            str(index): {"mode": mode, "equal": value == base} for index, (mode, value) in sorted(dependencies.items())
        }
    if tests_maps:
        first = next(iter(sorted(tests_maps)))
        summary["identity"]["mutmut_tests_equal"] = {
            str(index): value == tests_maps[first] for index, value in sorted(tests_maps.items())
        }
    summary["dependency_checks"] = {
        str(run["index"]): {
            key: value
            for key, value in run["probe"].get("dependency_checks", {}).items()
            if key not in ("profile_top_cumulative", "profile_top_self")
        }
        for run in plain
        if run["mode"] != "nocov"
    }
    return summary


def main() -> int:
    root = Path.cwd()
    report = Path(sys.argv[1])
    report.mkdir(parents=True, exist_ok=True)
    driver = report / "driver.py"
    shutil.copy(root / "tests" / "stats_coverage_driver.py", driver)
    spec = {
        "tests": os.environ.get("PROBE_TESTS", "tests/swarm_ledger/test_swarm_resize.py").split(),
        "paths": os.environ.get("PROBE_PATHS", "scripts/swarm_ledger/api/routes.py").split(),
    }
    rounds = int(os.environ.get("PROBE_ROUNDS", "3"))
    plan = schedule(rounds)
    stamp(
        f"probe plan: {len(plan)} runs, tests {spec['tests']}, mutated {spec['paths']}, cpus {os.sched_getaffinity(0)}"
    )
    runs = []
    for index, run in enumerate(plan):
        try:
            runs.append(one_run(root, report, driver, index, run, spec))
        except Exception as error:  # noqa: BLE001
            stamp(f"run {index} {run} failed: {error!r}")
            runs.append({"index": index, "round": run[0], "mode": run[1], "kind": run[2], "error": repr(error)})
        (report / "runs.json").write_text(json.dumps(runs, indent=1, sort_keys=True))
    summary = summarize(runs, report)
    (report / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    print(json.dumps({key: summary[key] for key in ("modes", "deltas", "identity")}, indent=1, sort_keys=True))
    for mode in MODES:
        stamp(f"top named functions, {mode}:")
        for name, cpu, count in summary["functions"].get(mode, [])[:25]:
            print(f"  {cpu:8.3f} s  x{count}  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
