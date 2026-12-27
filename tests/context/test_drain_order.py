"""A worker on a stopping hive gets the order to hand off from its session's own hook, whichever path took the item."""

from pathlib import Path
from typing import Any

import pytest

from hooks import config
from hooks.context import inbox_delivery
from scripts.hive import handoff_order
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import operator_grace
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG, SESSION = "sw", "drained-session"
WORKER, MASTER, SLAVE = "engineer@abcdef-0001", "master@abcdef-0002", "slave@abcdef-0003"
T0 = 1_800_000_000_000
HEAD = "HANDOFF PREPARATION"


class Seat:
    """One agent's session over a store in memory, with the hook's own clock."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, name: str, lane: str) -> None:
        from tests.store_double import StoreDouble

        self.swarm = RedisStore(StoreDouble())
        self.swarm.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
        self.agent = AgentRecord(name, lane, "t1", seat=f"{lane}-2@{SLUG}", state="working")
        self.swarm.put_agent(SLUG, self.agent)
        self.swarm.seats.occupy(self.agent.seat, name, at=1)
        self.inbox = InboxStore(self.swarm.redis, session_id=SESSION)
        self.now, self.name = T0, name
        self.env = {"AGENTIHOOKS_AGENT_NAME": name, "AGENTIHOOKS_SWARM": SLUG}
        monkeypatch.setattr("scripts.inbox.store.now_ms", lambda: self.now)
        monkeypatch.setattr("scripts.inbox.seen.now_ms", lambda: self.now)
        monkeypatch.setattr(inbox_delivery, "now_ms", lambda: self.now)
        monkeypatch.setattr(inbox_delivery, "connect", lambda environ: self.inbox)

    def order(self, text: str = handoff_order.ROLL) -> Item:
        return self.inbox.send(handoff_order.SENDER, self.name, text.format(hive="hive-five", slug=SLUG))

    def channel(self, item: Item) -> None:
        """The channel takes the item, as it does while the session waits or works."""
        assert self.inbox.deliver(item.id, self.name) is not None

    def tool_call(self, after_ms: int = 1_000) -> str:
        self.now += after_ms
        return inbox_delivery.pending_context(SESSION, self.env)


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    return tmp_path


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch) -> Seat:
    return Seat(monkeypatch, WORKER, "eng")


@pytest.mark.parametrize("text", [handoff_order.ROLL, handoff_order.ORDER])
@pytest.mark.feature("drain-order-by-hook")
def test_an_order_the_channel_delivered_is_given_by_the_hook_at_the_next_tool_call_and_once(
    worker: Seat, text: str
) -> None:
    order = worker.order(text)
    worker.channel(order)

    told = worker.tool_call()

    assert told.startswith(HEAD)
    assert order.text in told
    assert "# Handoff v2" in told
    assert f"agentihooks swarm {SLUG} handoff <doc> --reason operator --recap <recap>" in told
    assert "=== INBOX" not in told
    assert worker.tool_call() == ""


@pytest.mark.feature("drain-order-by-hook")
def test_an_order_confirmed_at_a_prompt_is_still_given_at_the_next_tool_call(worker: Seat) -> None:
    worker.channel(worker.order())
    worker.now += 1_000
    inbox_delivery.confirm_shown(SESSION, worker.env)

    assert worker.tool_call().startswith(HEAD)


@pytest.mark.feature("drain-order-by-hook")
def test_an_order_the_hook_takes_itself_comes_as_the_hooks_order_and_not_as_mail(worker: Seat) -> None:
    order = worker.order()

    told = worker.tool_call()

    assert told.startswith(HEAD)
    assert "=== INBOX" not in told
    assert worker.inbox.get(order.id).state == "delivered"
    assert worker.tool_call() == ""


@pytest.mark.feature("drain-order-by-hook")
def test_the_second_order_of_a_drain_is_given_once_more(worker: Seat) -> None:
    worker.channel(worker.order())
    assert worker.tool_call().startswith(HEAD)
    worker.channel(worker.order())

    assert worker.tool_call().startswith(HEAD)
    assert worker.tool_call() == ""


@pytest.mark.feature("drain-order-by-hook")
def test_two_open_orders_nobody_was_given_come_as_one(worker: Seat) -> None:
    worker.channel(worker.order())
    worker.now += 300_000
    worker.channel(worker.order())

    assert worker.tool_call().count(HEAD) == 1
    assert HEAD not in worker.tool_call()


@pytest.mark.feature("drain-order-by-hook")
def test_an_order_lifted_before_the_next_tool_call_is_never_given(worker: Seat) -> None:
    order = worker.order()
    worker.channel(order)
    worker.now += 1_000
    inbox_delivery.confirm_shown(SESSION, worker.env)
    worker.inbox.settle(order.id, handoff_order.SENDER, "cancel", "the hive stopped draining")

    assert worker.tool_call() == ""


@pytest.mark.feature("drain-order-by-hook")
def test_a_worker_that_handed_off_gets_nothing(worker: Seat) -> None:
    worker.channel(worker.order())
    operator_grace.hand_off(worker.swarm, SLUG, worker.agent, worker.now)

    assert HEAD not in worker.tool_call()


@pytest.mark.parametrize(("name", "lane"), [(MASTER, "master"), (SLAVE, "slave")])
@pytest.mark.feature("drain-order-by-hook")
def test_a_master_and_a_slave_get_their_order_as_mail_as_before(
    monkeypatch: pytest.MonkeyPatch, name: str, lane: str
) -> None:
    seat = Seat(monkeypatch, name, lane)
    order = seat.order(handoff_order.LEAVE)

    assert seat.tool_call().startswith(f"=== INBOX: message {order.id} from operator ===\n{order.text}\n")
    assert seat.tool_call() == ""


@pytest.mark.feature("drain-order-by-hook")
def test_other_mail_of_the_operator_stays_mail(worker: Seat) -> None:
    item = worker.inbox.send(handoff_order.SENDER, worker.name, "Rebase onto dev before you push.")

    assert worker.tool_call().startswith(f"=== INBOX: message {item.id} from operator ===")


@pytest.mark.feature("drain-order-by-hook")
def test_an_order_asks_the_store_as_often_as_any_other_open_item(worker: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    worker.channel(worker.order())
    asked: list[str] = []
    for name in ("unsettled", "confirm_shown", "pending_mail", "open_mail", "open_items"):
        plain: Any = getattr(worker.inbox, name)

        def counted(*args: Any, name: str = name, plain: Any = plain) -> Any:
            asked.append(name)
            return plain(*args)

        monkeypatch.setattr(worker.inbox, name, counted)

    assert worker.tool_call().startswith(HEAD)
    assert sorted(asked) == ["confirm_shown", "pending_mail", "unsettled"]


@pytest.mark.feature("drain-order-by-hook")
def test_a_disk_that_keeps_nothing_costs_the_mark_and_never_the_order(worker: Seat, home: Path) -> None:
    (home / "hook-state").write_text("")
    worker.channel(worker.order())

    assert worker.tool_call().startswith(HEAD)
