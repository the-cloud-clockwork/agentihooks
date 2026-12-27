"""Live check that a master killed in its seat without leaving it wakes its slave once, on this host or by the word of
its own hive, also where that hive names its pods, and that a live master, one still starting and one whose hive says
nothing wake nobody, asked of the installed slave seats pass over a stand in store."""

import json
import os
from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from scripts.feature_checks import master_revive_elsewhere

SLUG = "probe"
FRONT, MASTER_NAME, SLAVE_NAME = f"master@{SLUG}", "probe-master", "probe-slave"
HERE, ELSEWHERE = "probe-here", "probe-elsewhere"
NOW = 1_800_000_000_000
MINUTE_MS = 60_000


def _nothing(*_given: Any) -> Any:
    return []


def _wakes(
    live: set[str],
    told: list[str] | None = None,
    age_ms: int = 5 * MINUTE_MS,
    pods_named: bool = False,
    **recorded: Any,
) -> int:
    """How many wake items the slave gets over two passes, where ``told`` is the names the hive of the master reports,
    None for no report, and ``pods_named`` whether hives name their pods, whatever this machine is set to."""
    from scripts.hive import pod_identity, reports
    from scripts.inbox import store as inbox_store
    from scripts.swarm import commands, operator_grace, seat_launch
    from scripts.swarm.store import MASTER, SLAVE, AgentRecord
    from scripts.swarm_v2 import finished_seats, master_fence, masters, slave_seats

    config: Any = SimpleNamespace(state="running")
    given: dict[str, Any] = {"state": "working", "launched_at": NOW - age_ms, **recorded}
    agents = [
        AgentRecord(MASTER_NAME, MASTER, MASTER, seat=FRONT, **given),
        AgentRecord(SLAVE_NAME, SLAVE, SLAVE, seat=f"slave@{SLUG}", state="working"),
    ]
    store: Any = cast(Any, master_revive_elsewhere)._store(agents, config)
    if told is not None:
        store.redis[reports.key(recorded["hive"])] = json.dumps({"names": told, "observed_at": NOW})
    runtime: Any = MagicMock()
    runtime.live_names.return_value = {SLAVE_NAME, *live}
    inbox: Any = MagicMock()
    seats: Any = MagicMock()
    seats.count.return_value, seats.retired.return_value = 1, []
    with ExitStack() as patched:
        for swapped in (
            patch.dict(os.environ, {pod_identity.SETTING: str(pods_named)}),
            patch.object(commands, "hive_id", return_value=HERE),
            patch.object(inbox_store, "InboxStore", return_value=inbox),
            patch.object(masters, "held", return_value={FRONT: MASTER_NAME}),
            patch.object(masters, "MasterSeats", return_value=seats),
            patch.object(operator_grace, "seats", return_value=dict[str, str]()),
            patch.object(master_fence, "retiring", return_value=set[str]()),
            patch.object(seat_launch, "reserved", return_value=set[str]()),
            patch.object(finished_seats, "end", _nothing),
            patch.object(slave_seats, "_serve_requests", _nothing),
            patch.object(slave_seats, "_retire_orphans", _nothing),
            patch.object(slave_seats, "_paired", return_value=dict[str, Any]()),
        ):
            patched.enter_context(swapped)
        for at in (NOW, NOW + MINUTE_MS):
            slave_seats.run(SLUG, config, store, runtime, {}, at)
    return inbox.send.call_count


def woken() -> bool:
    """Whether a killed master wakes its slave once, and one that is live, starting or unread wakes nobody."""
    remote: dict[str, Any] = {"hive": ELSEWHERE, "runtime_target": {"host_id": ELSEWHERE}}
    podded: dict[str, Any] = {"hive": HERE, "runtime_target": {"host_id": HERE}, "pods_named": True}
    killed = [_wakes(set()), _wakes(set(), [SLAVE_NAME], **remote), _wakes(set(), [SLAVE_NAME], **podded)]
    held = [
        _wakes({MASTER_NAME}),
        _wakes(set(), state="starting"),
        _wakes(set(), age_ms=0),
        _wakes(set(), None, **remote),
        _wakes(set(), [], **remote),
        _wakes(set(), [SLAVE_NAME, MASTER_NAME], **podded),
        _wakes(set(), None, **podded),
    ]
    return killed == [1, 1, 1] and not any(held)
