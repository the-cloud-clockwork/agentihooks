"""Live check that a launch on a hive names its steps and reports their sum, played by the installed code through one lane
spoke over a bus held in memory."""

import contextlib
import io
import re
import sys
from types import SimpleNamespace
from typing import Any

SLUG, TASK = "probe", "probe-task"


def played() -> tuple[str, dict[str, int]]:
    """The error output of one launch and the launch timings its hive reports to the hub."""
    from scripts.events.config import BusConfig, QueuePolicy
    from scripts.events.envelope import Envelope
    from scripts.events.memory import open_bus
    from scripts.hive import launch_steps
    from scripts.hive.spoke import Spoke, SpokeConfig
    from scripts.swarm import readiness
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

    swarm: Any = SimpleNamespace(slug=SLUG)
    ids = {"execution_id": "run", "execution_generation": 1, "claim_generation": 1}
    reported: list[Any] = []

    def spawn(_: SpawnRequest) -> Outcome:
        launch_steps.launched("login")
        placed = SimpleNamespace(pane_id="pane", harness="claude", account="slot", launched_at=1)
        return Outcome("spawn", Status.OK, "local", placed)

    def request(event: Envelope) -> SpawnRequest:
        return SpawnRequest(swarm, "eng", "probe-agent", {"id": event.key, **ids})

    def launched(_: Envelope, placed: Any) -> None:
        reported.append(placed)

    def unread() -> Any:
        return None

    tasks: Any = SimpleNamespace(request=request, launched=launched)
    runtime: Any = SimpleNamespace(spawn=spawn)
    free = {"cpus": 32, "load5": 0, "available_mb": 60_000, "total_mb": 64_000}
    data: dict[str, Any] = {"lane": "eng", "generation": 1, "quota": {}}
    bus: Any = open_bus(BusConfig())
    output = io.StringIO()
    try:
        bus.queue(readiness.queue_name(SLUG, "eng"), QueuePolicy()).offer(
            Envelope("probe-offer", "task.ready", SLUG, "task", TASK, 1, 1, "readiness", data)
        )
        spoke = Spoke(SpokeConfig(swarm, "eng", "probe-hive"), bus, runtime, tasks, lambda: free, view=unread)
        with contextlib.redirect_stderr(output):
            spoke.poll()
    finally:
        bus.close()
    return output.getvalue(), getattr(reported[0], "launch_timings", {}) if reported else {}


def named() -> bool:
    """Whether the launch printed one line whose steps add up to its total and reported that total."""
    from scripts.hive import launch_steps

    output, reported = played()
    found = re.findall(rf"^hive: launch swarm={SLUG} task={TASK} .* launched after (\d+) ms (.*) then ", output, re.M)
    if len(found) != 1:
        return False
    total, steps = int(found[0][0]), re.findall(r"=(\d+)", found[0][1])
    return len(steps) > 1 and sum(map(int, steps)) == total == reported.get(launch_steps.TOTAL)


if __name__ == "__main__":
    sys.exit(0 if named() else 1)
