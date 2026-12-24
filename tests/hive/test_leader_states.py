"""Prints what the servers know when they first agree on a leader; proof branch only, always fails to print."""

import time
from typing import Any

import pytest

from tests.hive.test_account_push_nats import Cluster, three  # noqa: F401


@pytest.mark.parametrize("turn", range(12))
def test_states(three: Cluster, turn: int) -> None:  # noqa: F811
    begun, seen = time.monotonic(), list[Any]()
    leader = three.leader()
    until = time.monotonic() + 10
    while time.monotonic() < until:
        said = three.pinged()
        meta = {name: stats.get("jetstream", {}).get("meta", {}) for name, stats in said.items()}
        row = (
            leader,
            {name: (part.get("leader"), part.get("cluster_size")) for name, part in sorted(meta.items())},
            sorted(replica["name"] for replica in meta.get(leader, {}).get("replicas") or []),
        )
        if not seen or seen[-1][1] != row:
            seen.append((round(time.monotonic() - begun, 2), row))
        if len(row[2]) == 2:
            break
        time.sleep(0.05)
    pytest.fail("\n".join(f"MEASURE turn={turn} at={at} {row}" for at, row in seen), pytrace=False)
