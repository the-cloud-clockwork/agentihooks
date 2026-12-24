"""Prints what three servers say around a stop when they started late; proof branch only, always fails to print."""

import json
import time
from collections.abc import Iterator
from typing import Any

import pytest

from tests.hive import test_account_push_nats as pushes
from tests.hive.test_account_push_nats import Cluster, three  # noqa: F401


@pytest.fixture(autouse=True)
def late(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    pause, real = float(request.param), Cluster.start

    def start(cluster: Cluster, name: str) -> None:
        if name != "one":
            time.sleep(pause)
        real(cluster, name)

    monkeypatch.setattr(Cluster, "start", start)
    yield


def told(cluster: Cluster) -> dict[str, Any]:
    said = cluster.pinged()
    rows: dict[str, Any] = {}
    for name, stats in sorted(said.items()):
        meta = stats.get("jetstream", {}).get("meta")
        listed = sorted(replica["name"] for replica in (meta or {}).get("replicas") or [])
        rows[name] = [
            stats.get("active_servers"),
            meta and meta.get("leader"),
            meta and meta.get("cluster_size"),
            listed,
        ]
    return rows


@pytest.mark.parametrize("late", [0, 1, 3, 6], indirect=True)
@pytest.mark.parametrize("turn", range(3))
def test_states(three: Cluster, turn: int) -> None:  # noqa: F811
    begun, seen = time.monotonic(), list[str]()

    def note(what: str) -> None:
        row = json.dumps(told(three))
        if not seen or not seen[-1].endswith(row):
            seen.append(f"MEASURE turn={turn} {what} at={time.monotonic() - begun:.2f} {row}")

    try:
        leader = three.leader()
        note("led")
        down = next(name for name in pushes.NAMES if name not in (leader, "one"))
        three.stop(down)
        until = time.monotonic() + 8
        while time.monotonic() < until:
            note(f"stopped {down}")
    except AssertionError as error:
        note(f"failed {error}")
    pytest.fail("\n".join(seen), pytrace=False)
