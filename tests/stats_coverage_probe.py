"""Profile the mutation statistics collector with and without coverage, interleaved.

Diffcheck probe for the browser stats coverage cost task. Each run prepares a fresh mutation
workspace and runs one collector part through tests/stats_coverage_driver.py. Plain runs rotate
the modes in alternating order every round on the same runner; py-spy passes then sample only
the thread holding the GIL, with native frames, so their samples measure CPU per function.
"""

import contextlib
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

MODES = ("cov", "cov-bare", "nocov")
RATE = 100


def stamp(message: str) -> None:
    print(f"{time.strftime('%H:%M:%SZ', time.gmtime())} {message}", flush=True)


def schedule(rounds: int) -> list[tuple[int, str, str]]:
    runs = []
    for number in range(rounds):
        order = MODES if number % 2 == 0 else tuple(reversed(MODES))
        runs.extend((number, mode, "plain") for mode in order)
    if shutil.which("py-spy"):
        runs.extend((rounds, mode, "pyspy") for mode in ("nocov", "cov-bare", "cov-bare", "nocov"))
    return runs


def run_command(command: list[str], work: Path, env: dict[str, str], log: Path) -> int | None:
    with log.open("w") as stream:
        process = subprocess.Popen(
            command, cwd=work, env=env, stdout=stream, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            return process.wait(timeout=900)
        except subprocess.TimeoutExpired:
            return None
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def phases(log: Path) -> dict[str, float]:
    found = {}
    for line in log.read_text(errors="replace").splitlines():
        if line.startswith("Mutation stats phase: ") and line.endswith(" s"):
            name, _, seconds = line.removeprefix("Mutation stats phase: ").removesuffix(" s").rpartition(" ")
            with contextlib.suppress(ValueError):
                found[name] = float(seconds)
    return found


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
        sampled = ["--native", "--gil", "--subprocesses", "--rate", str(RATE), "--format", "raw"]
        command = ["py-spy", "record", *sampled, "--output", str(out / "pyspy.txt"), "--", *command]
    stamp(f"run {index} round {number} {mode} {kind}: start")
    started = time.monotonic()
    status = run_command(command, work, env, out / "run.log")
    result: dict[str, Any] = {"index": index, "round": number, "mode": mode, "kind": kind, "status": status}
    result.update(prepare_seconds=prepared, run_wall=time.monotonic() - started, phases=phases(out / "run.log"))
    for name in ("probe", "parent"):
        if (out / f"{name}.json").is_file():
            result[name] = json.loads((out / f"{name}.json").read_text())
    stats = work / "stats-0.json"
    if stats.is_file():
        collected = json.loads(stats.read_text())
        result["collected"] = {key: collected.get(key) for key in ("status", "cpu")}
        result["tests_count"] = len(collected.get("durations") or {})
        (out / "stats-0.json").write_text(json.dumps(collected, sort_keys=True))
    if kind == "pyspy":
        result["pyspy"] = {
            role: pyspy_summary(out / "pyspy.txt", (out / f"{role}.pid").read_text().strip())
            for role in ("child", "parent")
            if (out / f"{role}.pid").is_file() and (out / "pyspy.txt").is_file()
        }
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(cache, ignore_errors=True)
    cpu = result.get("probe", {}).get("cpu")
    stamp(f"run {index} round {number} {mode} {kind}: status {status}, collector cpu {cpu}")
    return result


def frame_name(frame: str) -> str:
    name, _, location = frame.rpartition(" (")
    if not name:
        return frame
    source = location.rstrip(")").split(":")[0].split("/")[-1]
    return f"{name} [{source}]"


def pyspy_summary(path: Path, pid: str) -> dict[str, Any]:
    marker = f"process {pid}:"
    inclusive: Counter = Counter()
    own: Counter = Counter()
    groups: Counter = Counter()
    total = 0
    for line in path.read_text(errors="replace").splitlines():
        stack, _, count = line.rpartition(" ")
        if not count.isdigit():
            continue
        frames = stack.split(";")
        starts = [number for number, frame in enumerate(frames) if frame.startswith("process ")]
        if not starts or not frames[starts[-1]].startswith(marker):
            continue
        samples = int(count)
        total += samples
        names = [frame_name(frame) for frame in frames[starts[-1] + 1 :]]
        for name in set(names):
            inclusive[name] += samples
        if names:
            own[names[-1]] += samples
        joined = ";".join(names)
        if "[tracer.c]" in joined:
            groups["coverage C tracer"] += samples
        if "measured_dependencies [stats_dependencies.py]" in joined:
            groups["measured_dependencies"] += samples
        if "Coverage.save [control.py]" in joined:
            groups["coverage save"] += samples
        if "collect_cached_stats [stats_cache.py]" in joined:
            groups["stats cache layer"] += samples
    return {
        "samples": total,
        "seconds": total / RATE,
        "groups_seconds": {name: count / RATE for name, count in groups.items()},
        "top_inclusive": [[name, count / RATE] for name, count in inclusive.most_common(80)],
        "top_self": [[name, count / RATE] for name, count in own.most_common(40)],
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


def summarize(runs: list[dict]) -> dict[str, Any]:
    plain = [run for run in runs if run["kind"] == "plain" and run.get("probe", {}).get("cpu") is not None]
    summary: dict[str, Any] = {"modes": {}, "deltas": {}, "child_functions": {}, "parent_functions": {}}
    for mode in MODES:
        chosen = [run for run in plain if run["mode"] == mode]
        summary["modes"][mode] = {
            "collector_cpu": spread([run["probe"]["cpu"] for run in chosen]),
            "test_run_process_cpu": spread([run["probe"]["phases"].get("test_run_process_cpu", 0.0) for run in chosen]),
            "dependencies_process_cpu": spread(
                [run["probe"]["phases"].get("dependencies_process_cpu", 0.0) for run in chosen]
            ),
            "parent_process_cpu": spread([run.get("parent", {}).get("parent_process_cpu", 0.0) for run in chosen]),
            "cache_save_wall": spread([run["phases"].get("cache save", 0.0) for run in chosen]),
            "wrapper_overhead_estimate": spread([run["probe"].get("wrapper_overhead_estimate", 0.0) for run in chosen]),
            "tests": sorted({run.get("tests_count") for run in chosen}, key=str),
            "statuses": [run["probe"].get("status") for run in chosen],
        }
        for role, key in (("probe", "child_functions"), ("parent", "parent_functions")):
            names: dict[str, list[float]] = {}
            for run in chosen:
                for name, row in run.get(role, {}).get("functions", {}).items():
                    names.setdefault(name, []).append(row["cpu"])
            ranked: list[tuple[str, float, int]] = [
                (name, statistics.fmean(values), len(values)) for name, values in names.items()
            ]
            summary[key][mode] = sorted(ranked, key=lambda row: -row[1])
    for mode in ("cov", "cov-bare"):
        pairs = []
        for number in sorted({run["round"] for run in plain}):
            left = [run["probe"]["cpu"] for run in plain if run["round"] == number and run["mode"] == mode]
            right = [run["probe"]["cpu"] for run in plain if run["round"] == number and run["mode"] == "nocov"]
            if left and right:
                pairs.append(left[0] - right[0])
        summary["deltas"][f"{mode} minus nocov"] = spread(pairs)
    summary["dependency_checks"] = {
        str(run["index"]): run["probe"].get("dependency_checks") for run in plain if run["mode"] == "cov"
    }
    summary["pyspy"] = [
        {
            "index": run["index"],
            "mode": run["mode"],
            "cpu": run.get("probe", {}).get("cpu"),
            **{
                role: {key: value for key, value in data.items() if key in ("seconds", "groups_seconds")}
                for role, data in run.get("pyspy", {}).items()
            },
        }
        for run in runs
        if run["kind"] == "pyspy"
    ]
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
    plan = schedule(int(os.environ.get("PROBE_ROUNDS", "3")))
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
    summary = summarize(runs)
    (report / "summary.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    print(json.dumps({key: summary[key] for key in ("modes", "deltas", "pyspy")}, indent=1, sort_keys=True))
    for role in ("child_functions", "parent_functions"):
        stamp(f"top named {role}, cov:")
        for name, cpu, count in summary[role].get("cov", [])[:25]:
            print(f"  {cpu:8.3f} s  x{count}  {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
