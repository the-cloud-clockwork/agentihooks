"""The fence of an agent whose hive pod is gone, as the pod that stays and the pod that comes back handle it."""

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import daemon, headroom, parts, pod_identity, pod_owner, registry, reports, starts
from scripts.swarm import idle, master_move
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2.runtime.base import Outcome, Status, Unqualified
from tests.helpers.hive_pods import Pods

pytestmark = pytest.mark.unit
HIVE, SLUG = "host", "fixture"
BEAT_MS = registry.BEAT_SECONDS * 1000
OK = Outcome("terminate", Status.OK, "local")
FOREIGN = Outcome("terminate", Status.REFUSED, "local", Unqualified.FOREIGN_NAMESPACE)


def runtime(ended: Outcome, runs: str = "", reaped: Status = Status.OK) -> Mock:
    """This pod's runtime: what it finds, and what it answers when told to end or reap an agent."""
    found = Mock()
    found.find.side_effect = lambda name: Outcome("find", Status.OK, "local", name if name == runs else None)
    found.terminate.return_value = ended
    found.reap.return_value = Outcome("reap", reaped, "local")
    return found


@pytest.fixture
def hive(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A hive of two pods whose fence names an agent of pod-0; this process is pod-1."""
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store: Any = RedisStore(redis)
    seconds, _ = redis.time()
    pods = Pods(monkeypatch, redis, HIVE, seconds * 1000)
    pods.acting = "pod-1"
    monkeypatch.setattr(pod_owner, "QUIET", {})
    store.create(SwarmConfig(SLUG, ".", 1, 0))
    name = store.next_name(SLUG, "eng")
    record = AgentRecord(name, "eng", "task", seat=f"eng-1@{SLUG}", launched_at=5, hive=HIVE, member="pod-0")
    agent = store.start_execution(SLUG, record)
    store.put_agent(SLUG, agent)
    row = json.dumps({"slug": SLUG, "generation": 1, "at": 1})
    redis.hset(master_move.fenced(HIVE), agent.execution_id, row)
    return SimpleNamespace(pods=pods, redis=redis, agent=agent)


def fenced(hive: SimpleNamespace) -> bool:
    return bool(hive.redis.hgetall(master_move.fenced(HIVE)))


def watch(hive: SimpleNamespace, acts: Any, span_ms: int, sign: Callable[[], None] = lambda: None) -> None:
    """This pod beats for ``span_ms`` while the other one leaves only ``sign``."""
    for _ in range(span_ms // BEAT_MS):
        hive.pods.now += BEAT_MS
        hive.pods.beat("pod-1")
        sign()
        daemon.fence(hive.redis, HIVE, acts)


@pytest.mark.parametrize("answer", [OK, FOREIGN])
@pytest.mark.feature("hive-gone-pod-fence")
def test_the_pod_that_stays_clears_the_fence_of_a_gone_pod_and_takes_starts_again(
    hive: SimpleNamespace, answer: Outcome
) -> None:
    acts = runtime(answer)
    hive.pods.lose("pod-1")

    assert daemon.fence(hive.redis, HIVE, acts) is True
    watch(hive, acts, reports.LOST_MS - BEAT_MS)
    assert fenced(hive)
    assert starts.held(hive.redis, HIVE) is True

    watch(hive, acts, BEAT_MS)
    assert not fenced(hive)
    assert daemon.fence(hive.redis, HIVE, acts) is False
    assert starts.held(hive.redis, HIVE) is False
    acts.terminate.assert_not_called()


@pytest.mark.parametrize("sign", ["headroom", "hook beat"])
@pytest.mark.feature("hive-gone-pod-fence")
def test_a_pod_that_is_only_slow_keeps_its_fence(hive: SimpleNamespace, sign: str) -> None:
    def headroom_read() -> None:
        reading = json.dumps({"measured_at": hive.pods.now})
        hive.redis.set(parts.key(headroom.key(HIVE), "pod-0"), reading)

    def hook_beat() -> None:
        beat: Any = idle.beat
        beat(hive.redis, SLUG, hive.agent.name, "working", hive.pods.now)

    acts = runtime(OK)
    hive.pods.lose("pod-1")
    watch(hive, acts, 2 * reports.LOST_MS, {"headroom": headroom_read, "hook beat": hook_beat}[sign])

    assert fenced(hive)
    assert starts.held(hive.redis, HIVE) is True
    acts.terminate.assert_not_called()


@pytest.mark.feature("hive-gone-pod-fence")
def test_the_fence_of_a_live_sibling_is_its_own_and_holds_no_starts_here(hive: SimpleNamespace) -> None:
    acts = runtime(OK)
    watch(hive, acts, 2 * reports.LOST_MS, lambda: hive.pods.beat("pod-0"))

    assert fenced(hive)
    assert daemon.fence(hive.redis, HIVE, acts) is False
    assert starts.held(hive.redis, HIVE) is False
    acts.terminate.assert_not_called()


@pytest.mark.parametrize("between", ["the pod came back", "nobody watched"])
@pytest.mark.feature("hive-gone-pod-fence")
def test_the_quiet_time_counts_again_from_a_return_or_a_gap_in_the_watch(hive: SimpleNamespace, between: str) -> None:
    acts = runtime(OK)
    hive.pods.lose("pod-1")
    watch(hive, acts, reports.LOST_MS - 4 * BEAT_MS)

    if between == "the pod came back":
        hive.pods.beat("pod-0")
        watch(hive, acts, registry.LIVE_MS)
    else:
        hive.pods.now += reports.LOST_MS
    watch(hive, acts, reports.LOST_MS - BEAT_MS)
    assert fenced(hive)

    watch(hive, acts, 3 * BEAT_MS)
    assert not fenced(hive)


@pytest.mark.feature("hive-gone-pod-fence")
def test_an_agent_of_a_gone_pod_that_runs_here_is_ended_here(hive: SimpleNamespace) -> None:
    acts = runtime(OK, runs=hive.agent.name)
    hive.pods.lose("pod-1")

    assert daemon.fence(hive.redis, HIVE, acts) is False
    acts.terminate.assert_called_once_with(hive.agent)
    assert not fenced(hive)


@pytest.mark.parametrize(
    ("switch", "answer", "reaped", "cleared"),
    [
        ("true", FOREIGN, Status.OK, True),
        ("true", FOREIGN, Status.REFUSED, False),
        ("true", Outcome("terminate", Status.REFUSED, "local", Unqualified.NO_NAMESPACE), Status.OK, False),
        ("false", FOREIGN, Status.OK, False),
    ],
)
@pytest.mark.feature("hive-gone-pod-fence")
def test_a_pod_back_under_its_name_clears_the_fence_of_its_former_agent_once_nothing_runs_under_that_name(
    hive: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    switch: str,
    answer: Outcome,
    reaped: Status,
    cleared: bool,
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)
    hive.pods.acting = "pod-0"
    acts = runtime(answer, reaped=reaped)

    assert daemon.fence(hive.redis, HIVE, acts) is not cleared
    assert starts.held(hive.redis, HIVE) is not cleared
    assert acts.reap.called is (switch == "true" and answer is FOREIGN)


@pytest.mark.feature("hive-gone-pod-fence")
def test_the_real_runtime_of_a_returned_pod_clears_its_fence_and_orders_no_other_hive_to_reap(
    hive: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm.runtime import HerdrRuntime, worker_runtime
    from scripts.swarm_v2.runtime.local import LocalHerdrRuntime

    target = {"process_namespace": "boot/pid:[1]", "pid": 7, "pid_start": 9}
    former = replace(hive.agent, runtime_target=target)
    monkeypatch.setattr(RedisStore, "execution", lambda *args: former)
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [])
    herdr = HerdrRuntime(tmp_path, run=Mock(), herdr=Mock())
    acts = LocalHerdrRuntime(herdr, namespace=lambda: "boot/pid:[2]", table=lambda: {})
    hive.pods.acting = "pod-0"

    assert acts.terminate(former).value is Unqualified.FOREIGN_NAMESPACE
    assert daemon.fence(hive.redis, HIVE, acts) is False
    assert not fenced(hive)
    assert worker_runtime().hive is None


@pytest.mark.parametrize(("answer", "cleared"), [(OK, True), (FOREIGN, False)])
@pytest.mark.feature("hive-gone-pod-fence")
def test_the_switch_off_leaves_the_answer_of_the_runtime_alone(
    hive: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, answer: Outcome, cleared: bool
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "false")
    acts = runtime(answer)
    hive.pods.lose("pod-1")

    assert daemon.fence(hive.redis, HIVE, acts) is not cleared
    watch(hive, acts, 2 * reports.LOST_MS)
    assert fenced(hive) is not cleared
    acts.terminate.assert_called_with(hive.agent)
    acts.reap.assert_not_called()


@pytest.mark.parametrize("fault", ["", "never clears", "clears at once", "always on"])
@pytest.mark.feature("hive-gone-pod-fence")
def test_the_fresh_session_check_fails_once_a_fence_stays_or_goes_too_early(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import hive_pod_owner
    from scripts.swarm import fresh_proof

    if fault == "never clears":
        monkeypatch.setattr(pod_owner, "gone", lambda *args: False)
    if fault == "clears at once":
        monkeypatch.setattr(pod_owner, "gone", lambda *args: True)
    if fault == "always on":
        monkeypatch.setattr(pod_identity, "enabled", lambda *args: True)

    assert fresh_proof.CHECKS["hive-gone-pod-fence"] is hive_pod_owner.gone_pod_fence
    assert hive_pod_owner.gone_pod_fence() is not bool(fault)
