import json
from typing import Any

import pytest

from scripts.hive import reports
from scripts.hive.orders import DONE, FOREIGN, RECEIPT_SECONDS, Ack, Orders, answer
from scripts.inbox import wake
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import idle
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import MASTER, AgentRecord
from tests.inbox.test_member_mail import MASTER_NAME, agent, hive_wakes, mail, redis, remote_codex, store
from tests.inbox.test_wake import FakeHerdr, FakeLedger

pytestmark = pytest.mark.unit
W = 300_000
FIXTURES = (agent, mail, redis, store)


class Broken(FakeHerdr):
    def prompt(self, agent: Any, text: str) -> None:
        raise TimeoutError("herdr hung")


class PaneOneHung(FakeHerdr):
    def prompt(self, agent: Any, text: str) -> None:
        if agent.pane_id == "p1":
            raise TimeoutError("herdr hung")
        super().prompt(agent, text)


def outcomes(inbox: InboxStore, item: Item) -> list[tuple[str, str]]:
    return [(e["event"], e["reason"]) for e in inbox.history(item.id) if e.get("event") in wake.OUTCOMES]


def stamps(inbox: InboxStore, item: Item) -> list[tuple[str, int]]:
    return [(e["by"], e["at"]) for e in inbox.history(item.id) if e.get("event") in wake.OUTCOMES]


def woken(inbox: InboxStore, item: Item) -> int:
    return [e.get("event") for e in inbox.history(item.id)].count(wake.WOKEN)


def idle_remote(redis: Any, agent: AgentRecord, at: int) -> AgentRecord:
    remote = remote_codex(redis, agent)
    idle.beat(redis, "sw", remote.name, idle.IDLE, at)
    return remote


def run(redis: Any, agents: list[AgentRecord], now: int, herdr: Any = None) -> list[str]:
    return wake.wake_pass(InboxStore(redis), "sw", agents, herdr or FakeHerdr({}), FakeLedger(), now, W)


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_hive_that_stopped_reporting_records_why_the_wake_failed(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    member, item = mail
    remote = idle_remote(redis, agent, item.created_at)
    redis.delete(reports.key("m1"))
    actions = run(redis, [remote], item.created_at + 1)
    assert outcomes(member, item) == [(wake.WAKE_FAILED, "hive m1 is not reporting")]
    assert stamps(member, item) == [(wake.BY, item.created_at + 1)]
    assert f"wake of {remote.name} for message {item.id} failed: hive m1 is not reporting" in actions
    assert woken(member, item) == 0


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_failed_pane_prompt_records_its_reason_once_and_the_wake_stays_unspent() -> None:
    import fakeredis

    inbox = InboxStore(fakeredis.FakeRedis(decode_responses=True))
    local = AgentRecord("sw-eng-1", "eng", "t1", pane_id="p1")
    item = inbox.send(MASTER_NAME, local.name, "review my diff")
    herdr = Broken({"p1": "idle"})
    actions = wake.wake_pass(inbox, "sw", [local], herdr, FakeLedger(), item.created_at + 1, W)
    wake.wake_pass(inbox, "sw", [local], herdr, FakeLedger(), item.created_at + 1 + W, W)
    reason = f"herdr could not prompt {local.name}: herdr hung"
    assert outcomes(inbox, item) == [(wake.WAKE_FAILED, reason)]
    assert f"wake of {local.name} for message {item.id} failed: {reason}" in actions
    assert woken(inbox, item) == 0


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_codex_pane_that_cannot_be_prompted_when_mail_lands_records_why() -> None:
    import fakeredis

    inbox = InboxStore(fakeredis.FakeRedis(decode_responses=True))
    codex = AgentRecord("sw-eng-2", "eng", "t2", pane_id="p2", harness="codex")
    item = inbox.send(MASTER_NAME, codex.name, "review mine")
    actions = wake.wake_now(inbox, "sw", [codex], Broken({"p2": "idle"}), item.created_at + 1, W)
    reason = f"herdr could not prompt {codex.name}: herdr hung"
    assert outcomes(inbox, item) == [(wake.WAKE_FAILED, reason)]
    assert stamps(inbox, item) == [(wake.BY, item.created_at + 1)]
    assert f"wake of {codex.name} for message {item.id} failed: {reason}" in actions
    assert woken(inbox, item) == 0


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_an_immediate_wake_and_a_failed_one_both_reach_the_tick_log() -> None:
    import fakeredis

    inbox = InboxStore(fakeredis.FakeRedis(decode_responses=True))
    ready = AgentRecord("sw-eng-2", "eng", "t2", pane_id="p2", harness="codex")
    hung = AgentRecord("sw-eng-1", "eng", "t1", pane_id="p1", harness="codex")
    first = inbox.send(MASTER_NAME, ready.name, "review mine")
    second = inbox.send(MASTER_NAME, hung.name, "review my diff")
    herdr = PaneOneHung({"p1": "idle", "p2": "idle"})
    actions = wake.wake_now(inbox, "sw", [ready, hung], herdr, second.created_at + 1, W)
    assert f"woke {ready.name} for message {first.id}" in actions
    assert (
        f"wake of {hung.name} for message {second.id} failed: herdr could not prompt {hung.name}: herdr hung" in actions
    )


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_failed_wake_and_a_wake_in_one_pass_both_reach_the_tick_log() -> None:
    import fakeredis

    inbox = InboxStore(fakeredis.FakeRedis(decode_responses=True))
    hung = AgentRecord("sw-eng-1", "eng", "t1", pane_id="p1")
    ready = AgentRecord("sw-eng-2", "eng", "t2", pane_id="p2")
    first = inbox.send(MASTER_NAME, hung.name, "review my diff")
    second = inbox.send(MASTER_NAME, ready.name, "review mine")
    herdr = PaneOneHung({"p1": "idle", "p2": "idle"})
    actions = wake.wake_pass(inbox, "sw", [hung, ready], herdr, FakeLedger(), second.created_at + 1, W)
    reason = f"herdr could not prompt {hung.name}: herdr hung"
    assert f"wake of {hung.name} for message {first.id} failed: {reason}" in actions
    assert f"woke {ready.name} for message {second.id}" in actions


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_prompt_failure_with_no_message_is_named_by_its_type() -> None:
    import fakeredis

    class Silent(FakeHerdr):
        def prompt(self, agent: Any, text: str) -> None:
            raise TimeoutError

    local = AgentRecord("sw-eng-1", "eng", "t1", pane_id="p1")
    why = wake._try_wake(fakeredis.FakeRedis(decode_responses=True), "sw", Silent({"p1": "idle"}), local)
    assert why == f"herdr could not prompt {local.name}: TimeoutError"


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_the_hive_wake_order_key_expires_with_the_command_receipt(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    _, item = mail
    remote = idle_remote(redis, agent, item.created_at)
    run(redis, [remote], item.created_at + 1)
    ttl = redis.ttl(idle.key("sw", wake.HIVE_WAKE, remote.name))
    assert RECEIPT_SECONDS - 5 <= ttl <= RECEIPT_SECONDS


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_hive_pane_with_no_hook_beat_records_the_skipped_wake(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    member, item = mail
    remote = remote_codex(redis, agent)
    actions = run(redis, [remote], item.created_at + 1)
    reason = f"no hook beat from {remote.name}, read as working"
    assert outcomes(member, item) == [(wake.WAKE_SKIPPED, reason)]
    assert stamps(member, item) == [(wake.BY, item.created_at + 1)]
    assert f"wake of {remote.name} for message {item.id} skipped: {reason}" in actions
    assert hive_wakes(redis) == []


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_two_skipped_wakes_in_one_pass_both_reach_the_tick_log(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    _, item = mail
    first = remote_codex(redis, agent)
    second = remote_codex(redis, AgentRecord("sw-eng-7", "eng", "t7"))
    other = InboxStore(redis).send(MASTER_NAME, second.name, "second contract")
    actions = run(redis, [first, second], other.created_at + 1)
    assert (
        f"wake of {first.name} for message {item.id} skipped: no hook beat from {first.name}, read as working"
        in actions
    )
    assert (
        f"wake of {second.name} for message {other.id} skipped: no hook beat from {second.name}, read as working"
        in actions
    )


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_skipped_wake_keeps_the_escalation_window(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    member, item = mail
    agents = [remote_codex(redis, agent), AgentRecord(MASTER_NAME, MASTER, MASTER, pane_id="pm")]
    run(redis, agents, item.created_at + 1)
    actions = run(redis, agents, item.created_at + W)
    assert f"raised message {item.id} to {MASTER_NAME}" in actions


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_foreign_hive_answer_is_recorded_and_no_order_is_repeated_until_it_is_read(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    member, item = mail
    remote = idle_remote(redis, agent, item.created_at)
    run(redis, [remote], item.created_at + 1)
    [order] = hive_wakes(redis)
    answer(redis, Orders(redis).command_receipt("m1", order.id), FOREIGN)
    actions = run(redis, [remote], item.created_at + 1 + W)
    reason = "hive m1 refused the last wake order: identity"
    assert outcomes(member, item) == [(wake.WAKE_FAILED, reason)]
    assert f"wake of {remote.name} for message {item.id} failed: {reason}" in actions
    assert len(hive_wakes(redis)) == 1
    run(redis, [remote], item.created_at + 1 + 2 * W)
    assert len(hive_wakes(redis)) == 2


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_two_due_items_share_one_refused_hive_answer_in_a_pass(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    member, item = mail
    second = InboxStore(redis).send("sender", agent.name, "second contract")
    remote = idle_remote(redis, agent, item.created_at)
    run(redis, [remote], second.created_at + 1)
    [order] = hive_wakes(redis)
    answer(redis, Orders(redis).command_receipt("m1", order.id), FOREIGN)
    run(redis, [remote], second.created_at + 1 + W)
    reason = "hive m1 refused the last wake order: identity"
    assert len(hive_wakes(redis)) == 1
    assert outcomes(member, item) == [(wake.WAKE_FAILED, reason)]
    assert outcomes(member, second) == [(wake.WAKE_FAILED, reason)]


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_an_unanswered_hive_wake_order_is_recorded_and_held_for_one_pass(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    member, item = mail
    remote = idle_remote(redis, agent, item.created_at)
    run(redis, [remote], item.created_at + 1)
    run(redis, [remote], item.created_at + 1 + W)
    assert outcomes(member, item) == [(wake.WAKE_FAILED, "hive m1 has not answered the last wake order")]
    assert len(hive_wakes(redis)) == 1
    assert woken(member, item) == 1
    run(redis, [remote], item.created_at + 1 + W + 60_000)
    assert len(hive_wakes(redis)) == 2
    assert woken(member, item) == 2


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_done_hive_answer_lets_the_next_wake_order_go_out(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Item]
) -> None:
    member, item = mail
    remote = idle_remote(redis, agent, item.created_at)
    run(redis, [remote], item.created_at + 1)
    [order] = hive_wakes(redis)
    answer(redis, Orders(redis).command_receipt("m1", order.id), Ack(DONE, {}))
    run(redis, [remote], item.created_at + 1 + W)
    assert len(hive_wakes(redis)) == 2
    assert woken(member, item) == 2
    assert outcomes(member, item) == []


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_the_command_answer_reads_none_until_the_hive_answers(redis: Any) -> None:
    orders = Orders(redis)
    receipt = orders.command_receipt("m1", "wake:e:1:x")
    assert orders.command_ack("m1", "wake:e:1:x") is None
    answer(redis, receipt, FOREIGN)
    assert orders.command_ack("m1", "wake:e:1:x") == FOREIGN
    assert json.loads(redis.hget(receipt, "ack"))["failure"] == "identity"


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_nudge_to_a_backend_that_is_not_local_logs_its_reason(capsys: pytest.CaptureFixture[str]) -> None:
    worker = AgentRecord("sw-eng-1", "eng", "t1", pane_id="p1", runtime_backend="app-server")
    sent: list[str] = []
    why = HerdrRuntime(herdr=lambda argv: sent.append(argv[-1]) or {}).nudge(worker, "check your task")
    assert why is None
    assert sent == []
    assert "swarm: no nudge for sw-eng-1: the app-server backend takes none" in capsys.readouterr().err
