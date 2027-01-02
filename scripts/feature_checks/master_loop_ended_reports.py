"""Live check that the master loop step reads the ended report of a pull request owner, asked of the installed step over
a planted hive report."""

import json
from collections.abc import Mapping, Sequence
from importlib import import_module
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm import naming

HIVE, EXECUTION, OWNER, TASK = "probe-hive", "probe-execution", naming.build("engineer", "a1b2c3", 1), "t1"
URL = "https://github.com/o/r/pull/1"


def _pass(status: str) -> tuple[bool, list[tuple[object, ...]]]:
    """Whether one pass over a report of ``status`` names its owner as gone, and the store reads of that pass."""
    from scripts.hive import join_report
    from scripts.swarm import cli, master_loop
    from scripts.swarm.store import AgentRecord
    from scripts.tick import registry
    from scripts.tick.adapters.fakes import FakeCoordination, FakeInbox, fake_tools
    from scripts.tick.deadline import Deadline
    from scripts.tick.steps import CallStep, host

    import_module("scripts.tick.steps.master_loop")
    step = cast(CallStep, next(step for step in registry.steps() if step.name == master_loop.STEP))
    now = cli.now_ms()
    report = json.dumps(
        {"agent": OWNER, "execution_id": EXECUTION, "generation": 1, "status": status, "heartbeat_at": now}
    )
    place = (
        ("redis.get", join_report.ended_key(HIVE, EXECUTION))
        if status == "ended"
        else ("redis.hget", join_report.key(HIVE), EXECUTION)
    )
    reads: list[tuple[object, ...]] = []

    def read(operation: str, args: Sequence[object], kwargs: Mapping[str, object], *, deadline: Deadline) -> Any:
        reads.append((operation, *args))
        return report if reads[-1] == place else None

    tools, box = fake_tools(), cast(dict[str, Any], {"live": set[str]()})
    task = {"id": TASK, "lane": "eng", "state": "pr", "claimed_by": OWNER, "pr_url": URL}
    values: dict[str, Any] = {
        "tools": tools.for_effects(step.effects),
        "slug": "probe",
        "doc": {"tasks": [task]},
        "view": object(),
        "agents": [AgentRecord(OWNER, "eng", TASK, hive=HIVE, execution_id=EXECUTION, generation=1)],
        "box": box,
        "deadline": Deadline.after(60),
    }
    with patch.object(cast(FakeCoordination, tools.coordination), "store_read", read):
        step.call(None, values.__getitem__)
    host.raise_held(box)
    sent = cast(FakeInbox, tools.inbox).calls
    return any(f"- {TASK} {URL}, owner {OWNER}" in str(call.args[1]).splitlines() for call in sent), reads


def reads_ended() -> bool:
    """Whether the step finishes its pass over an owner whose report has ended, reads that report and names the owner
    as gone, while an owner whose open report still beats is not named."""
    from scripts.hive import join_report

    try:
        gone, reads = _pass("ended")
        running, _ = _pass("running")
    except AttributeError:
        return False
    return gone and not running and ("redis.get", join_report.ended_key(HIVE, EXECUTION)) in reads
