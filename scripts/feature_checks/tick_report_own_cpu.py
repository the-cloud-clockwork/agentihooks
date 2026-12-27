"""Live check that the installed tick report ranks steps and lanes by their own thread CPU and shows reaped child CPU,
which counts every child of the process, only in its own column."""

from typing import Any


def _step(name: str, lane: str, own: float, child: float) -> dict[str, Any]:
    return {
        "pass_id": "probe",
        "step": name,
        "lane": lane,
        "wall_s": 1.0,
        "own_cpu_s": own,
        "reaped_child_cpu_s": child,
    }


def ranked() -> bool:
    """Whether a step that only overlapped busy children ranks below the one whose thread did the work."""
    from scripts.swarm import tick_report

    passes = [{"pass_id": "probe", "start_ms": 0, "end_ms": 1000, "wall_s": 1.0}]
    report = tick_report.summarize(passes, [_step("bystander", "slow", 1.0, 96.0), _step("worker", "tick", 3.0, 0.0)])
    steps = [(row["step"], row["cpu_share"], row.get("process_child_cpu_s")) for row in report["steps"]]
    lanes = {row["lane"]: row["cpu_share"] for row in report["lanes"]}
    return steps == [("worker", 75.0, 0.0), ("bystander", 25.0, 96.0)] and lanes == {"slow": 25.0, "tick": 75.0}
