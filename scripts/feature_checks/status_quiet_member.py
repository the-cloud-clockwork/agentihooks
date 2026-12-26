"""Live check that swarm status read by a hive member measures the quiet time of the agents that hive runs only, played
by the installed code over two made up agents and marks held in memory."""

import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.feature_checks.quiet_flag_hives import MINUTE_MS, _Marks  # pyright: ignore[reportPrivateUsage]

SLUG, HERE, ELSEWHERE = "probe", "engineer@abcdef-0001", "engineer@abcdef-0002"


def measured(reader: str) -> dict[str, int]:
    """The quiet minutes status finds as ``reader``, a hive member or '', for one agent on the hive ``own`` and one on
    the hive ``other``, both started 40 minutes ago with no progress mark."""
    from scripts.hive import scope
    from scripts.swarm import idle, status
    from scripts.swarm.store import AgentRecord

    now, marks = int(time.time() * 1000), _Marks()
    homes = {HERE: "own", ELSEWHERE: "other"}
    agents = [
        AgentRecord(name, "eng", name, execution_id="run", hive=hive, started_at=now - 40 * MINUTE_MS)
        for name, hive in homes.items()
    ]
    tasks = [{"id": name, "state": "claimed", "claimed_by": name} for name in homes]
    store: Any = SimpleNamespace(redis=marks)
    with (
        patch.object(scope, "member", return_value=reader),
        patch.object(
            scope, "hosts", return_value={name: hive if reader in ("", hive) else "" for name, hive in homes.items()}
        ),
        patch.object(idle, "waits", return_value=dict.fromkeys(homes)),
        patch.object(idle, "waited_each", return_value=dict.fromkeys(homes, 0)),
    ):
        return status.quiet_claims(store, SLUG, agents, tasks, now)


def own_only() -> bool:
    """Whether a member measures its own agent alone, while a reader that is no member measures both."""
    return measured("own") == {HERE: 40} and measured("") == {HERE: 40, ELSEWHERE: 40}
