"""Two pods of one hive publish one report: an agent is judged by the part of the pod it names."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import daemon, headroom, parts, pod_identity, registry, reports
from scripts.hub import reconciler
from scripts.swarm import execution
from scripts.swarm.pane import PaneObservation
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.helpers.hive_pods import Pods

pytestmark = pytest.mark.unit
HIVE, SLUG, NOW = "remote", "fixture", 1_793_166_000_000
LAUNCHED = NOW - 2 * reports.STARTUP_MS


@pytest.fixture
def pods(monkeypatch: pytest.MonkeyPatch) -> Pods:
    from tests.store_double import StoreDouble

    monkeypatch.setenv("SWARM_HIVE_ID", "controller")
    return Pods(monkeypatch, StoreDouble(), HIVE, NOW)


def agent(name: str, member: str, **fields: Any) -> AgentRecord:
    placed = {"hive": HIVE, "runtime_target": {"host_id": HIVE, "process_namespace": f"space-{member}"}, **fields}
    return AgentRecord(
        name,
        "eng",
        f"task-{name}",
        pane_id="w1:p1",
        execution_id=f"run-{name}",
        generation=1,
        launched_at=LAUNCHED,
        member=member,
        **placed,
    )


def part(pod: str, *names: str, at: int = NOW, **fields: Any) -> dict[str, Any]:
    """What ``pod`` reports when it runs ``names``, all in a pane of the id every pod numbers first."""
    return {
        "names": sorted(names),
        "panes": {"w1:p1": f"talk-{pod}"},
        "pane_ids": ["w1:p1"],
        "process_namespace": f"space-{pod}",
        "observed_at": at,
        "started_at": LAUNCHED - 1,
        "executions": {
            f"run-{name}": {"slug": SLUG, "name": name, "generation": 1, "pane": {"state": "working"}} for name in names
        },
        **fields,
    }


def publish(pods: Pods, pod: str, own: dict[str, Any]) -> dict[str, Any]:
    pods.acting = pod
    whole = parts.joined(pods.redis, HIVE, reports.key(HIVE), own, reports.joined)
    pods.redis.set(reports.key(HIVE), json.dumps(whole))
    return whole


@pytest.mark.feature("hive-pod-parts")
def test_neither_pods_agents_read_as_gone_and_a_dead_pods_agents_do(pods: Pods) -> None:
    first, second = agent("one", "pod-0"), agent("two", "pod-1")
    publish(pods, "pod-0", part("pod-0", "one"))
    whole = publish(pods, "pod-1", part("pod-1", "two"))
    read = reports.Reports(pods.redis)

    assert whole["names"] == ["one", "two"]
    assert set(whole["executions"]) == {"run-one", "run-two"}
    assert not read.gone(first) and not read.gone(second)
    assert not read.vanished(first, NOW) and not read.vanished(second, NOW)

    pods.lose("pod-1")
    whole = publish(pods, "pod-1", part("pod-1", "two", at=pods.now))
    assert (whole["names"], whole["silent"]) == (["one", "two"], [])
    assert not read.gone(first) and not read.vanished(first, pods.now)

    pods.redis.delete(parts.key(reports.key(HIVE), "pod-0"))
    whole = publish(pods, "pod-1", part("pod-1", "two", at=pods.now))
    assert whole["names"] == ["two"]
    assert read.gone(first) and read.vanished(first, pods.now)
    assert not read.gone(second)


@pytest.mark.feature("hive-pod-parts")
def test_a_live_pod_that_reported_nothing_yet_never_makes_its_agents_look_gone(pods: Pods) -> None:
    store: Any = RedisStore(pods.redis)
    silent, unnamed = agent("one", "pod-0"), agent("old", "")
    whole = publish(pods, "pod-1", part("pod-1", "two"))
    read = reports.Reports(pods.redis)

    assert whole["silent"] == ["pod-0"]
    for each in (silent, unnamed):
        assert not read.gone(each)
        assert not read.vanished(each, NOW)
        assert not execution._process_gone(store, each, Mock(reported=Mock(return_value=False)))
    assert read.gone(agent("lost", "pod-1"))


@pytest.mark.feature("hive-pod-parts")
def test_a_pod_held_in_a_long_beat_keeps_its_last_part_and_judges_no_later_launch(pods: Pods) -> None:
    publish(pods, "pod-0", part("pod-0", "one", at=NOW - 60_000))
    whole = publish(pods, "pod-1", part("pod-1", "two"))
    read = reports.Reports(pods.redis)

    assert whole["names"] == ["one", "two"]
    assert whole["observed_at"] == NOW - 60_000
    assert not read.gone(replace(agent("late", "pod-0"), launched_at=NOW - 1))
    assert pods.redis.ttl(parts.key(reports.key(HIVE), "pod-0")) == registry.BEAT_WINDOW_MS // 1000


@pytest.mark.feature("hive-pod-parts")
def test_a_pod_whose_beat_stalls_past_its_part_ends_no_agent_while_it_still_measures(pods: Pods) -> None:
    stalled, measured = agent("one", "pod-0"), parts.key(headroom.key(HIVE), "pod-0")
    publish(pods, "pod-0", part("pod-0", "one"))
    publish(pods, "pod-1", part("pod-1", "two"))
    pods.lose("pod-1")
    pods.redis.delete(parts.key(reports.key(HIVE), "pod-0"))
    pods.redis.set(measured, json.dumps({"measured_at": pods.now}))
    read = reports.Reports(pods.redis)

    for _ in range(2):
        whole = publish(pods, "pod-1", part("pod-1", "two", at=pods.now))
        assert whole["silent"] == ["pod-0"]
        assert not read.gone(stalled) and not read.vanished(stalled, pods.now)

    pods.redis.delete(measured)
    publish(pods, "pod-1", part("pod-1", "two", at=pods.now))
    assert read.gone(stalled)


@pytest.mark.feature("hive-pod-parts")
def test_a_restarted_pod_loses_only_its_own_agents(pods: Pods) -> None:
    publish(pods, "pod-0", part("pod-0", started_at=NOW - 1, process_namespace="space-new"))
    publish(pods, "pod-1", part("pod-1", "two"))
    read = reports.Reports(pods.redis)

    assert read.gone(agent("one", "pod-0"))
    assert not read.gone(agent("two", "pod-1"))


@pytest.mark.feature("hive-pod-parts")
def test_the_newer_part_wins_an_execution_both_pods_report(pods: Pods) -> None:
    stale = part("pod-0", "one", at=NOW - 30_000)
    stale["executions"]["run-one"]["pane"] = {"state": "exited"}
    publish(pods, "pod-1", part("pod-1", "one"))

    whole = publish(pods, "pod-0", stale)

    assert whole["executions"]["run-one"]["pane"] == {"state": "working"}


@pytest.mark.feature("hive-pod-parts")
def test_a_conversation_is_read_from_the_pane_of_the_pod_that_runs_the_agent(
    pods: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish(pods, "pod-0", part("pod-0", "one"))
    publish(pods, "pod-1", part("pod-1", "two"))
    talks = reports.Reports(pods.redis).conversations()

    assert talks[reports.pane_key(agent("one", "pod-0"))] == "talk-pod-0"
    assert talks[reports.pane_key(agent("two", "pod-1"))] == "talk-pod-1"
    assert reports.pane_key(agent("old", "")) == f"{HIVE}/w1:p1"

    monkeypatch.setenv(pod_identity.SETTING, "false")
    assert reports.pane_key(agent("one", "pod-0")) == f"{HIVE}/w1:p1"
    assert set(reports.Reports(pods.redis).conversations()) == {f"{HIVE}/w1:p1"}


@pytest.mark.feature("hive-pod-parts")
def test_the_hub_judges_an_execution_by_the_part_of_its_own_pod(pods: Pods) -> None:
    publish(pods, "pod-0", part("pod-0", pane_ids=["w9:p9"]))
    whole = publish(pods, "pod-1", part("pod-1", "two"))
    started: Any = SimpleNamespace(time=LAUNCHED, swarm=SLUG)

    def exited(found: AgentRecord) -> bool:
        return reconciler._exited(reports.judged(whole, found), started, found, NOW)

    assert exited(agent("one", "pod-0"))
    assert not exited(agent("two", "pod-1"))
    assert exited(agent("lost", "pod-gone"))


@pytest.mark.feature("hive-pod-parts")
def test_the_switch_off_writes_and_judges_as_a_hive_of_one_pod(pods: Pods, monkeypatch: pytest.MonkeyPatch) -> None:
    whole = publish(pods, "pod-0", part("pod-0", "one"))
    assert "pods" in whole
    monkeypatch.setenv(pod_identity.SETTING, "false")

    assert reports.judged(whole, agent("two", "pod-1")) is whole
    own = part("pod-1", "two")
    assert publish(pods, "pod-1", own) is own
    assert pods.redis.get(parts.key(reports.key(HIVE), "pod-1")) is None
    assert reports.Reports(pods.redis).gone(agent("one", "pod-0"))


@pytest.mark.feature("hive-pod-parts")
def test_a_report_of_a_pod_with_the_switch_off_ends_no_agent_of_another_pod(pods: Pods) -> None:
    pods.redis.set(reports.key(HIVE), json.dumps(part("pod-1", "two")))
    read = reports.Reports(pods.redis)

    assert not read.gone(agent("one", "pod-0")) and not read.vanished(agent("one", "pod-0"), NOW)
    assert read.gone(agent("two", "pod-1", runtime_target={"host_id": HIVE, "process_namespace": "older"}))
    assert read.gone(agent("old", ""))


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize(("switch", "expected"), [("true", False), ("false", True)])
def test_a_leaving_pod_never_takes_an_agent_whose_record_names_its_silent_sibling(
    pods: Pods, monkeypatch: pytest.MonkeyPatch, switch: str, expected: bool
) -> None:
    from scripts.hive import remove

    monkeypatch.setenv(pod_identity.SETTING, switch)
    leaving = remove.Leaving("pod-0", "space-pod-0", NOW, LAUNCHED)
    unplaced: dict[str, Any] = {"runtime_target": {}}

    assert remove._runs_on(pods.redis, agent("one", "pod-0", **unplaced), leaving, frozenset())
    assert remove._runs_on(pods.redis, agent("two", "pod-1", **unplaced), leaving, frozenset()) is expected


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize(("switch", "reported"), [("true", {"one", "stray"}), ("false", {"one", "two", "stray"})])
def test_a_pod_reports_only_the_agents_it_runs(
    pods: Pods, monkeypatch: pytest.MonkeyPatch, switch: str, reported: set[str]
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)
    store: Any = RedisStore(pods.redis)
    store.create(SwarmConfig(SLUG, ".", 1, 0))
    listed = [agent("one", "pod-0"), agent("two", "pod-1"), agent("stray", "", runtime_target={})]
    listed += [agent("other", "")] if switch == "true" else []
    monkeypatch.setattr(RedisStore, "agents", lambda self, slug: listed)
    monkeypatch.setattr("scripts.swarm.master_start.complete", lambda *args: False)
    herdr = Mock()
    herdr.live_names.return_value = {"one", "stray"}
    herdr.observe.return_value = PaneObservation("idle")
    herdr.bindings.return_value = herdr.conversations.return_value = {}
    herdr.herdr.return_value = {"panes": []}
    herdr.reported.return_value = True

    found = daemon.execution_report(pods.redis, HIVE, herdr)

    names = {entry["name"] for entry in found["executions"].values()}
    names |= {run.removeprefix("run-") for run in found["admitted"]}
    assert names == reported


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize(("switch", "seen"), [("true", "one"), ("false", "two")])
def test_a_pod_never_counts_its_siblings_agent_for_a_process_of_the_same_number(
    pods: Pods, monkeypatch: pytest.MonkeyPatch, switch: str, seen: str
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)
    listed = [
        agent("two", "pod-1", harness="claude", account="a"),
        agent("one", "pod-0", harness="claude", account="a"),
    ]
    store: Any = RedisStore(pods.redis)
    store.create(SwarmConfig(SLUG, ".", 1, 0))
    monkeypatch.setattr(RedisStore, "agents", lambda self, slug: listed)
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda *args: [])
    bound = SimpleNamespace(target="claude", process=SimpleNamespace(pid=12))
    monkeypatch.setattr("scripts.swarm.live_binding.bound_session", lambda found, local: bound)

    counted = daemon._executions(pods.redis, HIVE, {"claude": {12: "a"}})

    assert counted == {"claude:a": [f"run-{seen}"]}


@pytest.mark.feature("hive-pod-parts")
def test_the_sessions_of_both_pods_add_up_for_every_reader(pods: Pods) -> None:
    from scripts.routing import aggregate

    document = f"{registry.key(HIVE)}:sessions"
    counts = {
        "pod-0": {"claude:a": 2, "interactive:claude:a": 1, "_executions": {"claude:a": ["one"]}},
        "pod-1": {"claude:a": 1, "codex:b": 1, "_executions": {"claude:a": ["two"]}},
    }
    whole: dict[str, Any] = {}
    for pod, own in counts.items():
        pods.acting = pod
        whole = parts.joined(pods.redis, HIVE, document, own, parts.summed)
        pods.redis.set(document, json.dumps(whole))

    assert whole == {
        "claude:a": 3,
        "codex:b": 1,
        "interactive:claude:a": 1,
        "_executions": {"claude:a": ["one", "two"]},
    }
    pods.acting = "pod-0"
    assert aggregate.elsewhere(pods.redis, "claude", NOW / 1000, HIVE) == {"a": 1}


@pytest.mark.feature("hive-pod-parts")
def test_the_sessions_of_the_own_hive_are_not_counted_elsewhere_with_the_switch_off(
    pods: Pods, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.routing import aggregate

    document = f"{registry.key(HIVE)}:sessions"
    pods.redis.set(parts.key(document, "pod-1"), json.dumps({"claude:a": 1}))
    monkeypatch.setenv(pod_identity.SETTING, "false")

    assert aggregate.elsewhere(pods.redis, "claude", NOW / 1000, HIVE) == {}


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize(
    ("switch", "left"), [("true", {"stray"}), ("false", set())], ids=["with parts", "one shared report"]
)
def test_a_leaving_pod_takes_its_siblings_names_from_the_siblings_part(
    pods: Pods, monkeypatch: pytest.MonkeyPatch, switch: str, left: set[str]
) -> None:
    from scripts.hive import remove

    publish(pods, "pod-1", part("pod-1", "stray"))
    publish(pods, "pod-0", part("pod-0", "one"))
    monkeypatch.setenv(pod_identity.SETTING, switch)
    leaving = remove.Leaving("pod-0", "space-pod-0", NOW, LAUNCHED - 1)

    assert remove._sibling_names(pods.redis, HIVE, leaving) == left


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize("fault", ["", "hides its sibling", "counts a dead pod", "always on"])
def test_the_fresh_session_check_fails_once_a_pod_hides_its_sibling_or_a_dead_pod_counts_for_ever(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import hive_pod_parts
    from scripts.swarm import fresh_proof

    if fault == "hides its sibling":
        monkeypatch.setattr(parts, "joined", lambda redis, hive, document, own, join: own)
    if fault == "counts a dead pod":
        kept = {"names": ["one"], "observed_at": NOW, "started_at": NOW}
        monkeypatch.setattr(parts, "read", lambda redis, document, pod: kept)
    if fault == "always on":
        monkeypatch.setattr(pod_identity, "enabled", lambda *args: True)

    assert fresh_proof.CHECKS["hive-pod-parts"] is hive_pod_parts.read_as_one
    assert hive_pod_parts.read_as_one() is not bool(fault)
