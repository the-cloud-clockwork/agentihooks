import json
from typing import Any

import pytest

from scripts.hive.orders import FOREIGN, CommandOrder, Orders, answer
from scripts.inbox import wake
from scripts.inbox.store import InboxStore
from scripts.swarm import idle
from scripts.swarm.store import AgentRecord
from tests.inbox.test_member_mail import agent, mail, redis, remote_codex, store
from tests.inbox.test_wake import FakeHerdr, FakeLedger

pytestmark = pytest.mark.unit
W = 300_000
FIXTURES = (agent, mail, redis, store)


def foreign_hive(redis: Any, hive: str = "m1") -> int:
    orders = Orders(redis)
    entries = redis.xrange(orders.commands(hive))
    for entry_id, fields in entries:
        order = CommandOrder(**json.loads(fields["order"]))
        answer(redis, orders.command_receipt(hive, order.id), FOREIGN)
        redis.xdel(orders.commands(hive), entry_id)
    return len(entries)


@pytest.mark.feature("inbox-wake-outcomes-recorded")
def test_a_wake_pass_against_a_hive_that_answers_foreign_records_the_refusal(
    redis: Any, agent: AgentRecord, mail: tuple[InboxStore, Any]
) -> None:
    member, item = mail
    remote = remote_codex(redis, agent)
    idle.beat(redis, "sw", remote.name, idle.IDLE, item.created_at)
    inbox = InboxStore(redis)
    wake.wake_pass(inbox, "sw", [remote], FakeHerdr({}), FakeLedger(), item.created_at + 1, W)
    assert foreign_hive(redis) == 1
    actions = wake.wake_pass(inbox, "sw", [remote], FakeHerdr({}), FakeLedger(), item.created_at + 1 + W, W)
    reason = "hive m1 refused the last wake order: identity"
    assert f"wake of {remote.name} for message {item.id} failed: {reason}" in actions
    assert [(e["event"], e["reason"]) for e in member.history(item.id) if e.get("event") == wake.WAKE_FAILED] == [
        (wake.WAKE_FAILED, reason)
    ]
    assert foreign_hive(redis) == 0
