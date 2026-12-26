"""Two pods of one hive read one command stream: an order waits for the live pod that runs its agent."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import daemon, pod_identity, registry, starts
from scripts.hive.orders import Ack, CommandOrder, Consumer, Orders, alive
from scripts.swarm import live_binding, master_move
from scripts.swarm.delivery import marked
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import APP_SERVER_TRANSPORT, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2.runtime.base import Outcome, Status

pytestmark = pytest.mark.unit
HIVE, SLUG = "host", "fixture"


def ok(value: Any = None) -> Outcome:
    return Outcome("done", Status.OK, "local", value)


def runtime(runs: str = "") -> Mock:
    """A pod's runtime that finds only the agent it runs."""
    found = Mock()
    found.find.side_effect = lambda name: ok(name if name == runs else None)
    found.reap.return_value = found.terminate.return_value = found.command.return_value = ok()
    found.herdr.name_pane.return_value = found.herdr.reap_name.return_value = True
    found.recover.return_value = ok(SimpleNamespace(pane_id="new", launched_at=7))
    return found


@pytest.fixture
def pods(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """An agent of pod-0 on a hive with both pods live; ``acting`` is the pod this process acts as."""
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store: Any = RedisStore(redis)
    seconds, _ = redis.time()
    found = SimpleNamespace(acting="pod-1", now=seconds * 1000, redis=redis, store=store, orders=Orders(redis))
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: found.acting)
    monkeypatch.setattr(registry, "wall_ms", lambda: found.now)
    store.create(SwarmConfig(SLUG, ".", 1, 0))
    registry.beat(redis, HIVE, {"heartbeat_at": found.now})
    for pod in ("pod-0", "pod-1"):
        registry.join(redis, HIVE, pod, found.now)
    found.agent = running(store, "pod-0")
    return found


def running(store: Any, member: str, transport: str = "") -> AgentRecord:
    """An agent recorded on ``member`` that holds its task claim."""
    name = store.next_name(SLUG, "eng")
    record = AgentRecord(
        name,
        "eng",
        f"task-{name}",
        pane_id="pane",
        harness="codex",
        seat=f"eng-{int(name[-4:])}@{SLUG}",
        launched_at=5,
        hive=HIVE,
        transport=transport,
        member=member,
    )
    agent = store.start_execution(SLUG, record)
    store.put_agent(SLUG, agent)
    assert store.claim(SLUG, agent.task, name, 600_000)
    return agent


def order(action: str, agent: AgentRecord) -> CommandOrder:
    asked = CommandOrder(
        f"{action}:{agent.execution_id}:{agent.generation}",
        action,
        SLUG,
        agent.name,
        agent.execution_id,
        agent.generation,
        "go on",
    )
    return replace(asked, launched_at=agent.launched_at, pane_id=agent.pane_id) if action == "resume" else asked


def poll(pods: SimpleNamespace, pod: str, hive: Any) -> None:
    """Two beats of ``pod``: the second answers what a resume of the first left."""
    pods.acting = pod
    consumer = Consumer(pods.redis, HIVE, hive, pod=pod)
    consumer.offbeat = consumer.run_resume
    consumer.poll_commands()
    consumer.poll_commands()


def gone(pods: SimpleNamespace, left: str) -> None:
    """Every pod but ``left`` stops beating for longer than a heartbeat lives."""
    pods.now += registry.LIVE_MS + 1
    registry.join(pods.redis, HIVE, left, pods.now)


def acted(hive: Any) -> bool:
    calls = (hive.command, hive.recover, hive.terminate, hive.reap, hive.herdr.name_pane, hive.herdr.reap_name)
    return any(call.called for call in calls)


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize("action", ["nudge", "resume", "name", "retire"])
def test_an_order_read_by_the_sibling_stays_for_the_pod_that_runs_the_agent(pods: SimpleNamespace, action: str) -> None:
    asked = order(action, pods.agent)
    pods.orders.command(HIVE, asked)
    sibling, owner = runtime(), runtime(pods.agent.name)

    poll(pods, "pod-1", sibling)
    assert not acted(sibling)
    assert pods.orders.command_ack(HIVE, asked.id) is None

    poll(pods, "pod-0", owner)
    assert acted(owner)
    assert pods.orders.command_ack(HIVE, asked.id).status == "done"
    assert pods.redis.xlen(pods.orders.commands(HIVE)) == 0


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(("action", "answer"), [("nudge", "done"), ("retire", "done"), ("resume", "failed")])
def test_an_order_is_settled_by_the_sibling_once_the_owning_pod_is_gone_and_a_resume_opens_no_second_copy(
    pods: SimpleNamespace, action: str, answer: str
) -> None:
    asked = order(action, pods.agent)
    pods.orders.command(HIVE, asked)
    gone(pods, left="pod-1")
    sibling = runtime()

    poll(pods, "pod-1", sibling)

    assert acted(sibling) is (action != "resume")
    assert pods.orders.command_ack(HIVE, asked.id).status == answer
    assert pods.redis.xlen(pods.orders.commands(HIVE)) == 0
    [recorded] = [agent for agent in pods.store.agents(SLUG) if agent.name == pods.agent.name]
    assert (recorded.member, recorded.pane_id) == ("pod-0", "pane")


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_resume_names_its_pod_on_a_record_that_named_none(pods: SimpleNamespace) -> None:
    agent = running(pods.store, "")
    pods.orders.command(HIVE, order("resume", agent))

    poll(pods, "pod-1", runtime(agent.name))

    [recorded] = [each for each in pods.store.agents(SLUG) if each.name == agent.name]
    assert (recorded.member, recorded.pane_id) == ("pod-1", "new")


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_pod_restarted_under_its_name_resumes_its_managed_codex_agent_once_and_its_sibling_never(
    pods: SimpleNamespace,
) -> None:
    agent = running(pods.store, "pod-0", transport=APP_SERVER_TRANSPORT)
    assert live_binding.managed(agent)
    pods.orders.command(HIVE, order("resume", agent))
    registry.join(pods.redis, HIVE, "pod-0", pods.now + 1, started=True)
    sibling, restarted = runtime(), runtime()

    poll(pods, "pod-1", sibling)
    poll(pods, "pod-0", restarted)
    poll(pods, "pod-1", sibling)

    assert not acted(sibling)
    restarted.recover.assert_called_once()
    [recorded] = [each for each in pods.store.agents(SLUG) if each.name == agent.name]
    assert (recorded.member, recorded.pane_id) == ("pod-0", "new")


def wants(pods: SimpleNamespace, count: int) -> None:
    """The hive's record says how many pods its chart gives it."""
    registry.beat(pods.redis, HIVE, {"heartbeat_at": pods.now, registry.WANTED: count})


@pytest.mark.feature("hive-one-pod-resume")
def test_the_new_pod_of_a_one_pod_hive_resumes_the_agent_its_old_pod_lost(pods: SimpleNamespace) -> None:
    asked = order("resume", pods.agent)
    pods.orders.command(HIVE, asked)
    gone(pods, left="pod-new")
    wants(pods, 1)
    replacement = runtime()

    poll(pods, "pod-new", replacement)

    assert pods.orders.command_ack(HIVE, asked.id).status == "done"
    replacement.recover.assert_called_once()
    [recorded] = [each for each in pods.store.agents(SLUG) if each.name == pods.agent.name]
    assert (recorded.member, recorded.pane_id) == ("pod-new", "new")


@pytest.mark.feature("hive-one-pod-resume")
@pytest.mark.parametrize(
    ("count", "live"),
    [(2, ("pod-0", "pod-1")), (2, ("pod-1",)), (1, ("pod-0", "pod-1")), (1, ("pod-1", "pod-2"))],
    ids=["living neighbour", "gone neighbour", "old pod still live", "another pod live"],
)
def test_a_pod_never_resumes_the_agent_of_another_unless_it_took_its_place_alone(
    pods: SimpleNamespace, count: int, live: tuple[str, ...]
) -> None:
    pods.now += registry.LIVE_MS + 1
    for pod in live:
        registry.join(pods.redis, HIVE, pod, pods.now)
    wants(pods, count)
    pods.acting, neighbour = "pod-1", runtime()

    answer = Consumer(pods.redis, HIVE, neighbour, pod="pod-1").command(order("resume", pods.agent))

    assert answer.status == "failed"
    assert not acted(neighbour)
    [recorded] = [each for each in pods.store.agents(SLUG) if each.name == pods.agent.name]
    assert (recorded.member, recorded.pane_id) == ("pod-0", "pane")


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize("known", [True, False])
def test_a_reap_waits_for_the_pod_that_runs_the_named_agent(pods: SimpleNamespace, known: bool) -> None:
    name, targets = "stray", ""
    if known:
        name, targets = pods.agent.name, f":{pods.agent.execution_id}:{pods.agent.generation}"
    asked = CommandOrder(f"reap:{name}{targets}", "reap", SLUG if known else "", name)
    pods.orders.command(HIVE, asked)
    sibling = runtime()

    poll(pods, "pod-1", sibling)
    assert not acted(sibling)
    assert pods.orders.command_ack(HIVE, asked.id) is None

    poll(pods, "pod-0", runtime(name))
    assert pods.orders.command_ack(HIVE, asked.id) is not None


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_reap_names_the_pod_its_launch_was_acknowledged_from_before_the_record_does(pods: SimpleNamespace) -> None:
    agent = running(pods.store, "")
    asked = order("reap_execution", agent)
    receipt = pods.orders.launch_receipt(HIVE, SLUG, agent.execution_id, agent.generation)
    live = Ack("live", {"host_id": HIVE}, "", {"pane_id": "pane", "member": "pod-0"})
    pods.redis.hset(receipt, "ack", live.encode())
    pods.orders.command(HIVE, asked)
    sibling, owner = runtime(agent.name), runtime()

    poll(pods, "pod-1", sibling)
    assert not acted(sibling)
    poll(pods, "pod-0", owner)
    owner.terminate.assert_called_once()


@pytest.mark.feature("hive-pod-owner-acts")
def test_an_order_for_an_agent_no_record_places_goes_to_the_pod_that_finds_it_and_never_waits_forever(
    pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = order("nudge", running(pods.store, ""))
    pods.orders.command(HIVE, asked)
    neither = runtime()

    poll(pods, "pod-1", neither)
    assert not acted(neither)
    monkeypatch.setattr(Consumer, "_expired", lambda self, sent_at: True)
    poll(pods, "pod-1", neither)
    assert pods.orders.command_ack(HIVE, asked.id) is not None


@pytest.mark.feature("hive-pod-owner-acts")
def test_orders_left_for_the_sibling_never_hide_the_ones_behind_them(pods: SimpleNamespace) -> None:
    for number in range(40):
        pods.orders.command(HIVE, replace(order("nudge", pods.agent), id=f"nudge:{number}"))
    ours = running(pods.store, "pod-1")
    asked = order("nudge", ours)
    pods.orders.command(HIVE, asked)

    poll(pods, "pod-1", runtime(ours.name))

    assert pods.orders.command_ack(HIVE, asked.id).status == "done"
    assert pods.redis.xlen(pods.orders.commands(HIVE)) == 40


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_reap_with_no_readable_generation_never_stops_the_orders_behind_it(pods: SimpleNamespace) -> None:
    ours = running(pods.store, "pod-1")
    broken = CommandOrder(f"reap:{ours.name}:{ours.execution_id}:x", "reap", SLUG, ours.name)
    asked = order("nudge", ours)
    pods.orders.command(HIVE, broken)
    pods.orders.command(HIVE, asked)

    poll(pods, "pod-1", runtime(ours.name))

    assert pods.orders.command_ack(HIVE, broken.id).failure == "identity"
    assert pods.orders.command_ack(HIVE, asked.id).status == "done"


@pytest.mark.feature("hive-pod-owner-acts")
def test_the_switch_off_acts_on_every_order_as_before(pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "false")
    unnamed = running(pods.store, "")
    asked = [order("nudge", pods.agent), order("resume", unnamed)]
    for each in asked:
        pods.orders.command(HIVE, each)

    poll(pods, "pod-1", runtime())

    assert [pods.orders.command_ack(HIVE, each.id).status for each in asked] == ["done", "done"]
    [recorded] = [agent for agent in pods.store.agents(SLUG) if agent.name == unnamed.name]
    assert (recorded.pane_id, "member" in recorded.row()) == ("new", False)


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(
    ("switch", "alive_pod", "cleaned"), [("true", True, False), ("true", False, True), ("false", True, True)]
)
def test_a_failed_launch_is_cleaned_up_by_the_pod_that_started_it_while_it_lives(
    pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, switch: str, alive_pod: bool, cleaned: bool
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)
    launch: Any = SimpleNamespace(hive=HIVE, slug=SLUG, execution_id="x", generation=1)
    cleanup = json.dumps({"agent": pods.agent.row(), "failure": "refused"})
    pods.redis.hset(pods.orders.receipt(launch), mapping={"started": "1", "pod": "first", "cleanup": cleanup})
    if alive_pod:
        alive(pods.redis, HIVE, "first")
    hive = runtime()

    ack = Consumer(pods.redis, HIVE, hive, pod="second").apply(launch)

    assert hive.terminate.called is cleaned
    assert ack == (Ack("failed", {}, "refused", {"pane_id": "pane"}) if cleaned else None)


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(("switch", "ended"), [("true", {"own"}), ("false", {"own", "sibling"})])
def test_a_pod_ends_only_its_own_fenced_agents_and_a_fence_of_its_sibling_never_holds_it(
    pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, switch: str, ended: set[str]
) -> None:
    agents = {"sibling": pods.agent, "own": running(pods.store, "pod-1")}
    monkeypatch.setenv(pod_identity.SETTING, switch)
    fence = json.dumps({"slug": SLUG, "generation": 1, "at": 1})
    key = master_move.fenced(HIVE)
    pods.redis.hset(key, mapping={agent.execution_id: fence for agent in agents.values()})
    hive = runtime(agents["own"].name)

    assert daemon.fence(pods.redis, HIVE, hive) is False

    names = {call.args[0].name for call in hive.terminate.call_args_list}
    assert names == {agents[which].name for which in ended}
    assert set(pods.redis.hkeys(key)) == {agent.execution_id for which, agent in agents.items() if which not in ended}

    pods.redis.hset(key, agents["own"].execution_id, fence)
    hive.terminate.return_value = Outcome("terminate", Status.REFUSED, "local")
    assert daemon.fence(pods.redis, HIVE, hive) is True


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(
    ("switch", "member", "held"),
    [("true", "pod-0", False), ("true", "pod-1", True), ("true", "", True), ("false", "pod-0", True)],
)
def test_a_pod_takes_placed_starts_while_only_a_live_sibling_has_a_fenced_agent(
    pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, switch: str, member: str, held: bool
) -> None:
    fenced = running(pods.store, member)
    monkeypatch.setenv(pod_identity.SETTING, switch)
    fence = json.dumps({"slug": SLUG, "generation": 1, "at": 1})
    pods.redis.hset(master_move.fenced(HIVE), fenced.execution_id, fence)

    assert starts.held(pods.redis, HIVE) is held

    gone(pods, "pod-1")
    assert starts.held(pods.redis, HIVE) is True


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(
    ("switch", "holds", "typed"),
    [("true", True, True), ("true", False, False), ("true", None, False), ("false", False, True)],
)
def test_a_nudge_is_typed_only_into_a_pane_that_holds_the_agent(
    monkeypatch: pytest.MonkeyPatch, switch: str, holds: bool | None, typed: bool
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)
    agent = AgentRecord("engineer@1-0001", "eng", "task", pane_id="w1:p1")
    prompts: list[list[str]] = []

    def herdr(args: list[str]) -> dict[str, Any]:
        if args[:2] == ["agent", "get"]:
            if holds is None:
                raise RuntimeError("no such pane")
            return {"agent": {"name": agent.name if holds else "engineer@1-0002", "pane_id": "w1:p1"}}
        prompts.append(args)
        return {}

    failed = HerdrRuntime(herdr=herdr).nudge(agent, "check your task")

    assert prompts == ([["agent", "prompt", "w1:p1", marked("check your task")]] if typed else [])
    assert failed == (None if typed else "pane w1:p1 does not hold engineer@1-0001")
