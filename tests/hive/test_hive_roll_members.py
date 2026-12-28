"""A worker hive roll: the replacement pod joins the same hive and takes agents while the old pod drains its own."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.hive import handoff_order, join_report, lanes, placement, pod_identity, registry, remove, reports
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm_v2.runtime import process
from tests.hive.test_controller_launch import setup  # noqa: F401

pytestmark = pytest.mark.unit

NOW = 1_793_166_000_000
HIVE = "06db8fa06259f56a"
OLD, NEW = "worker-hive-old", "worker-hive-new"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    from tests.store_double import StoreDouble

    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", OLD)
    monkeypatch.setattr(registry, "wall_ms", lambda: NOW)
    monkeypatch.setattr(remove, "release", lambda store, hive, host, **kwargs: ([], []))
    redis = StoreDouble()
    registry.beat(redis, HIVE, {"heartbeat_at": NOW - 1_000})
    return redis


def _shown(client: Any) -> dict[str, Any]:
    record = registry.show(client, HIVE)
    assert record is not None
    return record


@pytest.mark.feature("hive-roll-member-drain")
def test_a_replacement_pod_joins_as_a_second_live_member_and_a_quiet_member_is_forgotten(client):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW)

    assert _shown(client)["members"] == {
        OLD: {"heartbeat_at": NOW - 5_000, "draining": "no"},
        NEW: {"heartbeat_at": NOW, "draining": "no"},
    }

    registry.join(client, HIVE, NEW, NOW + registry.LIVE_MS - 5_000)
    assert set(_shown(client)["members"]) == {OLD, NEW}
    registry.join(client, HIVE, NEW, NOW + registry.LIVE_MS - 4_999)
    assert _shown(client)["members"] == {NEW: {"heartbeat_at": NOW + registry.LIVE_MS - 4_999, "draining": "no"}}


@pytest.mark.feature("hive-roll-member-drain")
def test_the_old_pod_drain_leaves_the_hive_open_while_the_replacement_takes_agents(client):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - 1_000)

    assert registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping", NOW + 600_000)) is True

    record = _shown(client)
    assert record.get("draining") != "yes"
    assert "drains" not in record
    assert record["members"] == {
        OLD: {"heartbeat_at": NOW - 5_000, "draining": "yes"},
        NEW: {"heartbeat_at": NOW - 1_000, "draining": "no"},
    }
    assert (registry.member_draining(client, HIVE, OLD), registry.member_draining(client, HIVE, NEW)) == (True, False)
    assert placement.hosts("eng", record)


@pytest.mark.feature("hive-roll-member-drain")
def test_a_sole_or_stale_replacement_drains_the_whole_hive_as_before(client):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - registry.LIVE_MS - 1)

    assert registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping", NOW + 600_000)) is False

    record = _shown(client)
    assert record["draining"] == "yes"
    assert record["members"][OLD] == {"heartbeat_at": NOW - 5_000, "draining": "yes"}
    [entry] = record["drains"]
    assert (entry["draining"], entry["owner"], entry["reason"], entry["deadline_at"]) == (
        "yes",
        OLD,
        "the hive is stopping",
        NOW + 600_000,
    )
    assert not placement.hosts("eng", record)


@pytest.mark.feature("hive-roll-member-drain")
def test_a_replacement_last_heard_exactly_one_live_window_ago_still_keeps_the_hive_open(client):
    registry.join(client, HIVE, NEW, NOW - registry.LIVE_MS)

    assert registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping")) is True

    record = _shown(client)
    assert record.get("draining") != "yes"
    assert record["members"][OLD] == {"heartbeat_at": NOW, "draining": "yes"}


@pytest.mark.feature("hive-roll-member-drain")
def test_a_draining_member_whose_beats_lapsed_keeps_its_drain_on_its_next_beat(client):
    registry.join(client, HIVE, OLD, NOW - registry.LIVE_MS - 5_000)
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping"))

    registry.join(client, HIVE, OLD, NOW + registry.LIVE_MS + 2)

    assert _shown(client)["members"][OLD] == {"heartbeat_at": NOW + registry.LIVE_MS + 2, "draining": "yes"}


@pytest.mark.feature("hive-roll-member-drain")
def test_a_draining_replacement_takes_no_agents_so_the_hive_drains(client):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - 1_000)
    registry.leave(client, HIVE, NEW, registry.Drain(NEW, "the hive is stopping"))

    assert registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping")) is False
    assert _shown(client)["draining"] == "yes"


@pytest.mark.feature("hive-roll-member-drain")
def test_a_member_keeps_its_drain_across_beats_and_clears_it_only_when_it_starts_again(client):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - 1_000)
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping"))

    registry.join(client, HIVE, OLD, NOW)
    assert _shown(client)["members"][OLD] == {"heartbeat_at": NOW, "draining": "yes"}

    registry.join(client, HIVE, OLD, NOW + 1, started=True)
    assert _shown(client)["members"][OLD] == {"heartbeat_at": NOW + 1, "draining": "no"}


@pytest.mark.feature("hive-roll-member-drain")
def test_a_join_or_drain_check_of_an_unregistered_hive_writes_nothing(client):
    registry.join(client, "unregistered", OLD, NOW)

    assert registry.show(client, "unregistered") is None
    assert registry.member_draining(client, "unregistered", OLD) is False
    assert registry.member_draining(client, HIVE, "never-joined") is False


def _agent(name: str, namespace: str, task: str = "t1") -> AgentRecord:
    target = {"process_namespace": namespace} if namespace else {}
    return AgentRecord(name, "eng", task, seat=f"{name}-seat", hive=HIVE, state="working", runtime_target=target)


@pytest.mark.feature("hive-roll-member-drain")
def test_the_old_pod_drain_orders_only_its_own_agents_to_hand_off(client, monkeypatch):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - 1_000)
    client.set(reports.key(HIVE), json.dumps({"names": ["launching@1", "new@1"], "started_at": NOW - 60_000}))
    agents = [_agent("old@1", "boot/old"), _agent("new@1", "boot/new"), _agent("launching@1", "")]
    store = cast(
        RedisStore,
        SimpleNamespace(
            redis=client,
            slugs=lambda: ["fixture"],
            agents=lambda slug: agents,
            handoff_envelope=lambda slug, task: None,
        ),
    )
    ordered: list[list[str]] = []
    monkeypatch.setattr(remove, "_order", lambda inbox, sent, remaining, text, hive: ordered.append(_names(remaining)))
    monkeypatch.setattr(remove, "_recover", lambda store, hive, wait, remaining, host: f"recovered {_names(remaining)}")
    host = remove.Host(wall=lambda: NOW / 1000, clock=lambda: 0.0, sleep=lambda s: None, namespace=lambda: "boot/old")

    assert remove.settle(store, HIVE, 0, host, OLD) == (
        f"recovered ['old@1']; only member {OLD} drained, the hive stays open for its other members"
    )
    assert ordered == [["old@1"]]
    assert _shown(client).get("draining") != "yes"


POD_STARTED = NOW - 86_400_000


def _hub_admitted(client: Any, name: str, member: str) -> AgentRecord:
    report = {"agent": name, "execution_id": f"exec-{name}", "generation": 1, "status": "running", "member": member}
    client.hset(join_report.key(HIVE), f"exec-{name}", json.dumps(report))
    return AgentRecord(name, "eng", "t1", hive=HIVE, state="working", execution_id=f"exec-{name}", generation=1)


def _ordered_by_the_old_pod(client: Any, monkeypatch: pytest.MonkeyPatch, agents: list[AgentRecord]) -> list[str]:
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - 1_000)
    store = cast(
        RedisStore,
        SimpleNamespace(
            redis=client,
            slugs=lambda: ["fixture"],
            agents=lambda slug: agents,
            handoff_envelope=lambda slug, task: None,
        ),
    )
    ordered: list[list[str]] = []
    recovered: list[list[str]] = []
    monkeypatch.setattr(remove, "_order", lambda inbox, sent, remaining, text, hive: ordered.append(_names(remaining)))
    monkeypatch.setattr(
        remove,
        "_recover",
        lambda store, hive, wait, remaining, host: recovered.append(_names(remaining)) or "recovered",
    )
    monkeypatch.setattr(process, "started_ms", lambda: POD_STARTED)
    host = remove.Host(wall=lambda: NOW / 1000, clock=lambda: 0.0, sleep=lambda s: None, namespace=lambda: "boot/old")

    remove.settle(store, HIVE, 0, host, OLD)

    assert recovered == ordered
    return ordered[0] if ordered else []


@pytest.mark.feature("hive-roll-loses-no-work")
def test_a_leaving_member_with_a_live_sibling_orders_its_own_hub_admitted_agent_and_not_the_siblings(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents = [_hub_admitted(client, "old@1", OLD), _hub_admitted(client, "new@1", NEW)]

    assert _ordered_by_the_old_pod(client, monkeypatch, agents) == ["old@1"]


@pytest.mark.feature("hive-roll-loses-no-work")
def test_an_agent_that_records_a_namespace_is_picked_by_it_before_its_report(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    agents = [
        replace(_hub_admitted(client, "old@1", NEW), runtime_target={"process_namespace": "boot/old"}),
        replace(_hub_admitted(client, "new@1", OLD), runtime_target={"process_namespace": "boot/new"}),
    ]

    assert _ordered_by_the_old_pod(client, monkeypatch, agents) == ["old@1"]


@pytest.mark.feature("hive-roll-loses-no-work")
@pytest.mark.parametrize(
    ("report", "launched_at", "expected"),
    [
        (None, 0, ["unmarked@1"]),
        ({"names": ["unmarked@1"], "started_at": NOW - 60_000}, 0, []),
        ({"names": ["another@1"], "started_at": NOW - 60_000}, 0, ["unmarked@1"]),
        ({"names": ["unmarked@1"], "started_at": POD_STARTED}, 0, ["unmarked@1"]),
        ({"names": ["unmarked@1"], "started_at": POD_STARTED + 5_000}, 0, ["unmarked@1"]),
        ({"names": ["unmarked@1"], "started_at": POD_STARTED + 5_001}, 0, []),
        (None, NOW - 1, ["unmarked@1"]),
        (None, NOW, []),
    ],
)
def test_an_agent_with_neither_mark_is_the_leaving_pods_unless_a_sibling_lists_it_or_it_launched_after_the_drain(
    client: Any,
    monkeypatch: pytest.MonkeyPatch,
    report: dict[str, Any] | None,
    launched_at: int,
    expected: list[str],
) -> None:
    if report is not None:
        client.set(reports.key(HIVE), json.dumps(report))
    agents = [replace(_agent("unmarked@1", ""), launched_at=launched_at)]

    assert _ordered_by_the_old_pod(client, monkeypatch, agents) == expected


@pytest.mark.feature("hive-roll-loses-no-work")
def test_the_roll_order_names_the_other_pod_and_an_order_sent_with_the_old_text_is_still_an_order() -> None:
    sent = handoff_order.ROLL.format(hive=HIVE, slug="fixture")
    old = sent.replace("on this hive's other pod or on another hive.", "on another hive.")

    assert sent.endswith("The runtime starts your successor on this hive's other pod or on another hive.")
    assert old != sent
    for text in (sent, old):
        assert handoff_order.is_order(cast(Any, SimpleNamespace(sender=handoff_order.SENDER, text=text)))
        assert not handoff_order.is_order(cast(Any, SimpleNamespace(sender=handoff_order.SENDER, text=f"{text} More.")))


@pytest.mark.feature("hive-roll-member-drain")
def test_a_drain_with_no_member_named_still_waits_on_every_agent_of_the_hive(client, monkeypatch):
    agents = [_agent("old@1", "boot/old"), _agent("new@1", "boot/new")]
    store = cast(
        RedisStore,
        SimpleNamespace(
            redis=client,
            slugs=lambda: ["fixture"],
            agents=lambda slug: agents,
            handoff_envelope=lambda slug, task: None,
        ),
    )
    monkeypatch.setattr(remove, "_order", lambda inbox, sent, remaining, text, hive: None)
    monkeypatch.setattr(remove, "_recover", lambda store, hive, wait, remaining, host: f"recovered {_names(remaining)}")
    host = remove.Host(wall=lambda: NOW / 1000, clock=lambda: 0.0, sleep=lambda s: None, namespace=lambda: "boot/old")

    assert remove.settle(store, HIVE, 0, host) == "recovered ['old@1', 'new@1']"
    record = _shown(client)
    assert record["draining"] == "yes"
    assert "members" not in record


@pytest.mark.feature("hive-roll-member-drain")
def test_a_member_drain_whose_pod_namespace_is_unreadable_drains_the_whole_hive(client, monkeypatch):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - 1_000)
    agents = [_agent("old@1", "boot/old"), _agent("new@1", "boot/new")]
    store = cast(
        RedisStore,
        SimpleNamespace(
            redis=client,
            slugs=lambda: ["fixture"],
            agents=lambda slug: agents,
            handoff_envelope=lambda slug, task: None,
        ),
    )
    monkeypatch.setattr(remove, "_order", lambda inbox, sent, remaining, text, hive: None)
    monkeypatch.setattr(remove, "_recover", lambda store, hive, wait, remaining, host: f"recovered {_names(remaining)}")
    host = remove.Host(wall=lambda: NOW / 1000, clock=lambda: 0.0, sleep=lambda s: None, namespace=lambda: "")

    assert remove.settle(store, HIVE, 0, host, OLD) == "recovered ['old@1', 'new@1']"
    record = _shown(client)
    assert record["draining"] == "yes"
    assert record["members"][OLD]["draining"] == "no"


@pytest.mark.feature("hive-roll-member-drain")
def test_a_sole_member_drain_waits_on_every_agent_of_the_hive(client, monkeypatch):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    agents = [_agent("old@1", "boot/old"), _agent("new@1", "boot/new")]
    store = cast(
        RedisStore,
        SimpleNamespace(
            redis=client,
            slugs=lambda: ["fixture"],
            agents=lambda slug: agents,
            handoff_envelope=lambda slug, task: None,
        ),
    )
    monkeypatch.setattr(remove, "_order", lambda inbox, sent, remaining, text, hive: None)
    monkeypatch.setattr(remove, "_recover", lambda store, hive, wait, remaining, host: f"recovered {_names(remaining)}")
    host = remove.Host(wall=lambda: NOW / 1000, clock=lambda: 0.0, sleep=lambda s: None, namespace=lambda: "boot/old")

    assert remove.settle(store, HIVE, 0, host, OLD) == "recovered ['old@1', 'new@1']"
    record = _shown(client)
    assert record["draining"] == "yes"
    assert record["members"][OLD]["draining"] == "yes"
    [entry] = record["drains"]
    assert (entry["owner"], entry["reason"], entry["deadline_at"]) == (OLD, "the hive is stopping", NOW)


@pytest.mark.feature("hive-roll-member-drain")
def test_a_member_leaving_a_hive_that_never_recorded_members_drains_the_whole_hive(client):
    assert registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping")) is False

    record = _shown(client)
    assert record["draining"] == "yes"
    assert record["members"] == {OLD: {"heartbeat_at": NOW, "draining": "yes"}}


STOPPING, REMOVING = "the hive is stopping", "hive remove"


def _reasons(client: Any) -> list[str]:
    return [entry["reason"] for entry in _shown(client)["drains"]]


def _drain(client: Any, reason: str) -> None:
    registry.update(client, HIVE, ["draining=yes"], drain=registry.Drain("someone", reason))


def _start(client: Any, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: client)
    arguments = ["set", "--keep", "--started", "--reason", "the worker started", HIVE, "ui=no", "ephemeral=yes"]
    assert cli.main(arguments) == 0
    return _shown(client)


@pytest.mark.feature("hive-start-keeps-drain")
def test_a_start_after_the_pods_own_stop_opens_the_hive_again(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", "true")
    registry.join(client, HIVE, OLD, NOW - 5_000)
    assert registry.leave(client, HIVE, OLD, registry.Drain(OLD, STOPPING)) is False

    record = _start(client, monkeypatch)

    assert (record["draining"], record["ephemeral"]) == ("no", "yes")
    assert _reasons(client) == [STOPPING, "the worker started"]


@pytest.mark.feature("hive-start-keeps-drain")
def test_a_start_opens_a_hive_the_sweep_drained_while_it_was_quiet(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import sweep

    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", "true")
    _drain(client, sweep.REASON)

    assert _start(client, monkeypatch)["draining"] == "no"


@pytest.mark.feature("hive-start-keeps-drain")
@pytest.mark.parametrize("reason", [REMOVING, "hive set", "release roll"])
def test_a_start_keeps_a_drain_set_by_hive_remove_or_a_person(
    client: Any, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", "true")
    _drain(client, reason)

    record = _start(client, monkeypatch)

    assert (record["draining"], record["ephemeral"]) == ("yes", "yes")
    assert _reasons(client) == [reason]


@pytest.mark.feature("hive-start-keeps-drain")
def test_a_drain_set_while_a_pod_was_stopping_is_recorded_and_kept_by_the_next_start(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", "true")
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, STOPPING))
    _drain(client, REMOVING)
    _drain(client, REMOVING)

    assert _reasons(client) == [STOPPING, REMOVING]
    assert _start(client, monkeypatch)["draining"] == "yes"


@pytest.mark.feature("hive-start-keeps-drain")
def test_a_pod_that_stops_during_a_set_drain_leaves_its_reason_in_place(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", "true")
    _drain(client, REMOVING)
    store = cast(RedisStore, SimpleNamespace(redis=client, slugs=lambda: []))
    host = remove.Host(wall=lambda: NOW / 1000, clock=lambda: 0.0, sleep=lambda s: None, namespace=lambda: "boot/old")

    remove.settle(store, HIVE, 0, host, OLD)

    assert _reasons(client) == [REMOVING]
    assert _start(client, monkeypatch)["draining"] == "yes"


@pytest.mark.feature("hive-start-keeps-drain")
def test_a_setting_other_than_the_drain_records_nothing_on_a_draining_hive(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_POD_IDENTITY", "true")
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, STOPPING))

    registry.update(client, HIVE, ["max-agents=4"], drain=registry.Drain(OLD, "the chart sets the agent cap"))

    assert _reasons(client) == [STOPPING]


@pytest.mark.feature("hive-start-keeps-drain")
def test_a_second_drain_adds_no_entry_while_the_switch_is_off(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_HIVE_POD_IDENTITY", raising=False)
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, STOPPING))

    _drain(client, REMOVING)

    assert _reasons(client) == [STOPPING]


@pytest.mark.feature("hive-start-keeps-drain")
def test_a_started_flag_lifts_no_drain_while_the_switch_is_off(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_HIVE_POD_IDENTITY", raising=False)
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, STOPPING))

    assert _start(client, monkeypatch)["draining"] == "yes"
    assert _reasons(client) == [STOPPING]


def _names(remaining: list[tuple[str, AgentRecord]]) -> list[str]:
    return [agent.name for _, agent in remaining]


@pytest.mark.feature("hive-roll-member-drain")
def test_the_pod_prestop_drain_names_this_pod_as_the_leaving_member(monkeypatch):
    from scripts.hive import cli

    seen: list[tuple[str, int, str]] = []
    monkeypatch.setattr(cli, "redis_client", lambda: "redis")
    monkeypatch.setattr("scripts.swarm.store.RedisStore", lambda redis: redis)
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: HIVE)
    monkeypatch.setattr(registry, "member_name", lambda: OLD)
    monkeypatch.setattr(remove, "settle", lambda store, hive, wait, host, member: seen.append((hive, wait, member)))

    cli._drain(42)

    assert seen == [(HIVE, 42, OLD)]


@pytest.mark.feature("hive-roll-member-drain")
def test_the_member_name_is_this_host_name(monkeypatch):
    monkeypatch.setattr(registry.socket, "gethostname", lambda: "agentihooks-worker-hive-7c9f")

    assert registry.member_name() == "agentihooks-worker-hive-7c9f"


@pytest.mark.feature("hive-roll-member-drain")
def test_a_draining_member_polls_no_lane_spoke_beats_presence_and_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    polled: list[tuple] = []
    waits: list[float] = []
    asked: list[tuple] = []
    beaten: list[tuple] = []
    state = iter([True, False])
    monkeypatch.setattr(lanes, "run_once", lambda *args: polled.append(args) or ["started"])
    monkeypatch.setattr(lanes, "draining", lambda store, hive: asked.append((store, hive)) or next(state))
    monkeypatch.setattr(lanes, "beat", lambda *args: beaten.append(args))
    monkeypatch.setattr(lanes, "stop_once", lambda *args: [])

    lanes.run("store", "bus", "runtime", "hive", ("eng",), waits.append, passes=range(2))

    assert len(polled) == 1
    assert beaten == [("store", "bus", "hive")]
    assert waits == [lanes.IDLE_S]
    assert asked == [("store", "hive"), ("store", "hive")]


@pytest.mark.feature("hive-roll-member-drain")
def test_the_lane_drain_gate_reads_this_pods_member_and_a_store_without_redis_is_never_draining(client, monkeypatch):
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - 1_000)
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping"))
    store = SimpleNamespace(redis=client)

    monkeypatch.setattr(registry, "member_name", lambda: OLD)
    assert lanes.draining(store, HIVE) is True
    monkeypatch.setattr(registry, "member_name", lambda: NEW)
    assert lanes.draining(store, HIVE) is False
    monkeypatch.setattr(registry, "member_name", lambda: OLD)
    assert lanes.draining("store", HIVE) is False


@pytest.mark.feature("hive-roll-member-drain")
def test_the_daemon_first_beat_clears_its_drain_and_a_draining_member_polls_no_run_order(client, monkeypatch):
    from scripts.hive import daemon, run_consumer

    report = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    monkeypatch.setattr(daemon, "observe", lambda **kwargs: report)
    monkeypatch.setattr(daemon.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(daemon, "JOINED", set())
    monkeypatch.setattr(registry, "member_name", lambda: OLD)
    polled: list[str] = []
    monkeypatch.setattr(run_consumer.RunConsumer, "poll", lambda self: polled.append(self.hive))
    registry.join(client, HIVE, NEW, NOW)
    registry.join(client, HIVE, OLD, NOW)
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping"))

    daemon.beat(client, HIVE)

    assert polled == [HIVE]
    assert _shown(client)["members"][OLD] == {"heartbeat_at": NOW, "draining": "no"}
    assert daemon.JOINED == {HIVE}

    registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping"))
    daemon.beat(client, HIVE)

    assert polled == [HIVE]
    assert _shown(client)["members"][OLD] == {"heartbeat_at": NOW, "draining": "yes"}


@pytest.mark.feature("hive-roll-member-drain")
def test_a_fenced_member_that_is_not_draining_still_polls_no_run_order(client, monkeypatch):
    from scripts.hive import daemon, run_consumer

    report = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    monkeypatch.setattr(daemon, "observe", lambda **kwargs: report)
    monkeypatch.setattr(daemon.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(daemon, "fence", lambda redis, hive, runtime: True)
    monkeypatch.setattr(registry, "member_name", lambda: NEW)
    polled: list[str] = []
    monkeypatch.setattr(run_consumer.RunConsumer, "poll", lambda self: polled.append(self.hive))

    daemon.beat(client, HIVE)

    assert polled == []
    assert _shown(client)["members"][NEW]["draining"] == "no"


def _held_beat(client: Any, monkeypatch: pytest.MonkeyPatch, until: int) -> set[str]:
    """The pods of the hive ``until`` ms after the old pod's last whole beat, while its ten second thread runs and the
    new pod beats."""
    own = [OLD]
    monkeypatch.setattr(registry, "member_name", lambda: own[0])
    registry.join(client, HIVE, OLD, NOW)
    for later in range(10_000, until + 1, 10_000):
        own[0] = OLD
        registry.touch(client, HIVE, NOW + later)
        own[0] = NEW
        registry.join(client, HIVE, NEW, NOW + later)
    return set(_shown(client)["members"])


@pytest.mark.feature("hive-pod-identity")
def test_a_pod_whose_beat_is_held_for_two_minutes_stays_in_the_hive_while_its_thread_runs(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")

    assert _held_beat(client, monkeypatch, 120_000) == {OLD, NEW}
    assert _shown(client)["members"][OLD] == {"heartbeat_at": NOW + 120_000, "draining": "no"}


@pytest.mark.feature("hive-pod-identity")
def test_the_thread_leaves_the_pod_heartbeat_alone_while_the_switch_is_off(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _held_beat(client, monkeypatch, 120_000) == {NEW}


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize(("past", "kept"), [(0, {OLD, NEW}), (10_000, {NEW})])
def test_a_pod_whose_beat_never_ends_leaves_the_hive_after_the_beat_window(
    client: Any, monkeypatch: pytest.MonkeyPatch, past: int, kept: set[str]
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")

    assert _held_beat(client, monkeypatch, registry.BEAT_WINDOW_MS + registry.LIVE_MS + past) == kept


@pytest.mark.feature("hive-pod-identity")
def test_the_thread_never_adds_a_pod_the_hive_does_not_list(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: "never-joined")

    registry.touch(client, HIVE, NOW)

    assert "members" not in _shown(client)


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize("on", [True, False])
def test_the_daemon_beat_keeps_the_release_of_its_own_pod_only_while_the_switch_is_on(
    client: Any, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    from scripts.hive import daemon

    report = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    monkeypatch.setenv(pod_identity.SETTING, str(on))
    monkeypatch.setattr(daemon, "observe", lambda **kwargs: report)
    monkeypatch.setattr(daemon.time, "time", lambda: NOW / 1000)
    monkeypatch.setattr(daemon.updater, "installed_version", lambda: "2.17.843")
    monkeypatch.setattr(registry, "member_name", lambda: NEW)

    daemon.beat(client, HIVE)

    release = {"version": "2.17.843"} if on else {}
    assert _shown(client)["members"][NEW] == {"heartbeat_at": NOW, "draining": "no", **release}


@pytest.mark.feature("hive-roll-member-drain")
def test_hive_list_names_each_member_and_whether_it_takes_agents(client, monkeypatch, capsys):
    from scripts.hive import cli

    monkeypatch.setattr(cli, "redis_client", lambda: client)
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    registry.update(client, HIVE, ["ui=no"])
    registry.join(client, HIVE, OLD, NOW - 5_000)
    registry.join(client, HIVE, NEW, NOW - 1_000)
    registry.leave(client, HIVE, OLD, registry.Drain(OLD, "the hive is stopping"))

    assert cli.main(["list"]) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[1:3] == [
        f"  member {NEW}\ttaking agents\theartbeat 1000 ms ago",
        f"  member {OLD}\tdraining\theartbeat 5000 ms ago",
    ]


@pytest.mark.feature("hive-roll-member-drain")
def test_admission_counts_the_agents_of_both_members_against_one_hive_cap(setup, monkeypatch):  # noqa: F811
    from scripts.hive import launch

    hive = setup.hive["id"]
    agents = [
        AgentRecord(f"eng@{n}", "eng", f"t{n}", hive=hive, state="working", runtime_target={"process_namespace": ns})
        for n, ns in enumerate(("boot/old", "boot/old", "boot/new"))
    ]
    monkeypatch.setattr(setup.store, "agents", lambda slug: agents)

    listed = next(found for found in launch.loaded_hives(setup.store) if found["id"] == hive)

    assert (listed["agents"], listed["room"]) == (3, 0)
    assert listed["refusal"] == "max agents: 3 of 3 agents on the hive, fits 0 more"
