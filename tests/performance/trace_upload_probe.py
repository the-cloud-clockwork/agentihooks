import json
import os
import resource
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from tests.performance.hook_cost_probe import ROOT, FunctionCosts


def measure(session: str, source: Path, first: bool, profiled: bool) -> dict[str, Any]:
    costs = FunctionCosts()
    entry_cpu = time.process_time()
    before = 0.0 if first else time.process_time()
    started = time.perf_counter()
    if profiled:
        sys.setprofile(costs.trace)
        threading.setprofile(costs.trace)
    from hooks.observability.trace_flush import flush_once

    code = flush_once(session, str(source))
    elapsed = time.perf_counter() - started
    if first:
        fields = Path("/proc/self/stat").read_text().rpartition(")")[2].split()
        elapsed = time.clock_gettime(time.CLOCK_BOOTTIME) - int(fields[19]) / os.sysconf("SC_CLK_TCK")
    usage = resource.getrusage(resource.RUSAGE_SELF)
    cpu = usage.ru_utime + usage.ru_stime - before
    sys.setprofile(None)
    threading.setprofile(None)
    from hooks.observability.agent_trace import _cursor

    state = _cursor(session)
    return {
        "exit_code": code,
        "cpu_seconds": cpu,
        "export_path_cpu": usage.ru_utime + usage.ru_stime - entry_cpu,
        "harness_bootstrap_cpu": entry_cpu if first else 0.0,
        "wall_seconds": elapsed,
        "source_bytes": source.stat().st_size,
        "accepted_bytes": state.get("source", {}).get("accepted_bytes", 0),
        "deferred": bool(state.get("deferred_source") or state.get("overflow") or state.get("pending")),
        "functions": costs.snapshot(),
    }


def worker(folder: Path, target: str, resident: bool) -> None:
    from tests.performance.trace_cost_probe import add_turn

    source = folder / "transcript.jsonl"
    session = f"upload-{target}-{folder.name}"
    if not resident:
        row = measure(session, source, True, folder.name.endswith("profiled"))
        (folder / "measurement.json").write_text(json.dumps(row))
        return
    rows = []
    for index, stage in enumerate(("cold", "repeat", "append")):
        if stage == "append":
            add_turn(source, target, 100_000)
        row = measure(session, source, index == 0, False)
        row["stage"] = stage
        rows.append(row)
    for attempt in range(8):
        if not rows[-1]["deferred"]:
            break
        row = measure(session, source, False, False)
        row["stage"] = f"drain-{attempt + 1}"
        rows.append(row)
    (folder / "measurements.json").write_text(json.dumps(rows))


def uploads(folder: Path, endpoint: str) -> list[dict[str, Any]]:
    from tests.performance.trace_cost_probe import add_turn, trace_environment, transcript

    rows = []
    for target in ("claude", "codex"):
        for count in (32, 1024):
            for mode in ("fresh", "resident", "profiled"):
                case = folder.parent.parent / f"trace-upload-{target}-{count}-{mode}"
                env = trace_environment(case / "home", target, endpoint)
                source = case / "transcript.jsonl"
                transcript(source, target, count)
                stages = ["cold", "repeat", "append"] if mode == "fresh" else ["cold"]
                for stage in stages:
                    if stage == "append":
                        add_turn(source, target, 100_000)
                    call = [
                        sys.executable,
                        "-m",
                        "tests.performance.trace_upload_probe",
                        str(case),
                        target,
                        str(int(mode == "resident")),
                    ]
                    result = subprocess.run(
                        call, cwd=ROOT, env=env, text=True, capture_output=True, timeout=90, check=False
                    )
                    assert result.returncode == 0, result.stderr[-2000:]
                    measured = json.loads(
                        (case / ("measurements.json" if mode == "resident" else "measurement.json")).read_text()
                    )
                    measured = measured if isinstance(measured, list) else [measured]
                    for row in measured:
                        row.update(
                            target=target,
                            turns=count,
                            mode=mode,
                            stage=row.get("stage", stage),
                        )
                    if mode == "fresh" and stage != "cold" and stage != "repeat" and measured[-1]["deferred"]:
                        drains = sum(value.startswith("drain-") for value in stages)
                        if drains < 8:
                            stages.append(f"drain-{drains + 1}")
                    rows.extend(measured)
                    (folder / "uploader.json").write_text(json.dumps(rows, sort_keys=True))
    return rows


if __name__ == "__main__":
    worker(Path(sys.argv[1]), sys.argv[2], bool(int(sys.argv[3])))
