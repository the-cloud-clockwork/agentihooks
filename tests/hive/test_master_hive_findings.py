"""Master hive list: a master waiting on its listed hive raises the master hive unavailable finding."""

from typing import Any

import pytest

NOW = 10_000_000


def swarm(*listed: str) -> Any:
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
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
    placement_waits.observe(store, "sw", "eng", "task", "no live hive takes engineer", NOW - 9_000)
    [found] = master_hive_findings.findings(store, "sw", store.config("sw"), NOW)
    assert (found.kind, found.subject, found.measure) == ("master hive unavailable", "root", 5_000)
    assert found.evidence == (f"Master waiting since {NOW - 5_000}: {reason}",)
    assert found.threshold == "a master waiting on the master hive list"


@pytest.mark.feature("master-hive-list-finding")
def test_the_finding_measures_the_longest_master_wait() -> None:
    from scripts.hive import master_hive_findings, placement_waits

    store = swarm("root")
    reason = "no listed master hive is live: root"
    placement_waits.observe(store, "sw", "master", "master", reason, NOW - 5_000)
    placement_waits.observe(store, "sw", "master", "master-2", reason, NOW - 7_000)
    [found] = master_hive_findings.findings(store, "sw", store.config("sw"), NOW)
    assert (found.measure, found.evidence) == (7_000, (f"Master waiting since {NOW - 7_000}: {reason}",))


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
    found = [
        row
        for row in status.findings(store, "sw", store.config("sw"), [], [])
        if row["kind"] == "master hive unavailable"
    ]
    assert [row["subject"] for row in found] == ["root, vm"]


@pytest.mark.feature("master-hive-list-finding")
def test_the_finding_names_the_first_live_listed_hive_the_master_waits_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import launch, master_hive_findings, placement_waits, registry

    down = {**registry._default("down", "no"), "heartbeat_at": 1}
    hives = [down, {**registry._default("root", "no"), "heartbeat_at": NOW}]
    monkeypatch.setattr(launch, "loaded_hives", lambda _store: hives)
    store = swarm("down", "root")
    reason = "no Claude account has room after hive sessions: login CLOSED"
    placement_waits.observe(store, "sw", "master", "master", reason, NOW - 5_000)
    [found] = master_hive_findings.findings(store, "sw", store.config("sw"), NOW)
    assert (found.subject, found.summary) == ("root", "The master waits for its listed hive root")


@pytest.mark.feature("master-hive-list-finding")
@pytest.mark.parametrize(("seat", "hive"), [("master", "root"), ("master-2", "root")])
def test_the_finding_names_the_hive_of_the_seat_that_waits(
    monkeypatch: pytest.MonkeyPatch, seat: str, hive: str
) -> None:
    from scripts.hive import launch, master_hive_findings, placement_waits, registry

    hives = [{**registry._default(name, "no"), "heartbeat_at": NOW} for name in ("root", "vm")]
    monkeypatch.setattr(launch, "loaded_hives", lambda _store: hives)
    store = swarm("root", "vm")
    placement_waits.observe(store, "sw", "master", seat, "no hive for master has room", NOW - 5_000)
    [found] = master_hive_findings.findings(store, "sw", store.config("sw"), NOW)
    assert (found.subject, found.summary) == (hive, f"The master waits for its listed hive {hive}")
