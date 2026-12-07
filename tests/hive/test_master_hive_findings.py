"""Master hive list: a master waiting on its listed hive raises the master hive unavailable finding."""

from typing import Any

import pytest

NOW = 10_000_000


def swarm(*listed: str) -> Any:
    import fakeredis

    from scripts.swarm.store import RedisStore, SwarmConfig

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("sw", "/repo", 1, 1, master_hives=list(listed)))
    return store


@pytest.mark.feature("master-hive-list-finding")
@pytest.mark.parametrize(
    "reason",
    ["no listed master hive is live: root", "no Claude account has room after hive sessions: login CLOSED"],
)
def test_a_master_waiting_on_its_listed_hive_raises_one_finding(reason: str) -> None:
    from scripts.hive import master_hive_findings, placement_waits

    store = swarm("root")
    placement_waits.observe(store, "sw", "master", "master", reason, NOW - 5_000)
    placement_waits.observe(store, "sw", "eng", "task", "no live hive takes engineer", NOW - 5_000)
    [found] = master_hive_findings.findings(store, "sw", store.config("sw"), NOW)
    assert (found.kind, found.subject, found.measure) == ("master hive unavailable", "root", 5_000)
    assert found.evidence == (f"Master waiting since {NOW - 5_000}: {reason}",)


@pytest.mark.feature("master-hive-list-finding")
def test_no_finding_without_a_list_or_without_a_master_wait() -> None:
    from scripts.hive import master_hive_findings, placement_waits

    unlisted = swarm()
    placement_waits.observe(unlisted, "sw", "master", "master", "no listed master hive is live: root", NOW)
    assert master_hive_findings.findings(unlisted, "sw", unlisted.config("sw"), NOW) == []
    listed = swarm("root")
    assert master_hive_findings.findings(listed, "sw", listed.config("sw"), NOW) == []


@pytest.mark.feature("master-hive-list-finding")
def test_swarm_status_lists_the_finding() -> None:
    from scripts.hive import placement_waits
    from scripts.swarm import status

    store = swarm("root", "vm")
    placement_waits.observe(store, "sw", "master", "master", "no listed master hive is live: root, vm", status.now_ms())
    kinds = [found["kind"] for found in status.findings(store, "sw", store.config("sw"), [], [])]
    assert "master hive unavailable" in kinds
