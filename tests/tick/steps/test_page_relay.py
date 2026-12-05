"""The page relay tick step shows the operator's pending items from this swarm on the ledger page and closes them,
reading only the pending items however many closed items the operator's inbox holds."""

from typing import Any

import pytest

from scripts.inbox.store import InboxStore, Item, close_reason
from scripts.swarm import delivery
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"


class Page:
    """A ledger page that records every chat line and entry comment the relay posts, in order."""

    def __init__(self) -> None:
        self.posts: list[tuple[str, str, str, str]] = []

    def relay(self, slug: str, text: str, by: str, op_id: str = "", reply_to: str = "") -> None:
        assert slug == SLUG
        self.posts.append(("chat", op_id, by, text))

    def relay_comment(self, slug: str, entry: str, text: str, by: str, op_id: str, reply_to: str = "") -> None:
        assert slug == SLUG
        self.posts.append((entry, op_id, by, text))


def swarm() -> RedisStore:
    """A swarm sw with two engineers, a ci agent and a seated master, on its own fake Redis."""
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", 2, 1))
    for name, lane, pane in (("sw-eng-1", "eng", "p1"), ("sw-eng-2", "eng", "p2"), ("sw-ci-1", "ci", "p3")):
        store.put_agent(SLUG, AgentRecord(name, lane, "t", pane_id=pane))
    store.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", pane_id="pm", seat=f"master@{SLUG}"))
    store.seats.occupy(f"master@{SLUG}", "sw-master-1", 1)
    return store


def mixed(store: RedisStore) -> tuple[InboxStore, dict[str, Item]]:
    """An operator inbox holding pending items from this swarm, a departed agent, another swarm and a stranger, an
    answer on a ledger entry, and done and cancelled items, its pending index built before the first send."""
    box = InboxStore(store.redis)
    box.pending_items("operator")
    box.about("op-1", "phases/p1")
    asked = box.send("operator", "sw-master-1", "is the phase done", item_id="op-1")
    departed = store.names.next(SLUG, "eng")
    store.create(SwarmConfig("elsewhere", "/repo", 1, 1))
    items = {
        "swarm": box.send("sw-eng-1", "operator", "the slow job is fixed"),
        "done": box.send("sw-eng-2", "operator", "already answered"),
        "foreign": box.send(store.names.next("elsewhere", "eng"), "operator", "from another swarm"),
        "cancelled": box.send("sw-ci-1", "operator", "withdrawn before it was shown"),
        "departed": box.send(departed, "operator", "handed off before any branch existed"),
        "stranger": box.send("someone-else", "operator", "not from this swarm"),
        "answer": box.reply(asked.id, "sw-master-1", "the phase is done"),
    }
    box.close(items["done"].id, "operator", "done", "answered elsewhere")
    box.close(items["cancelled"].id, "operator", "cancel", "withdrawn")
    return box, items


def every_item_rule(box: InboxStore, agents: list[AgentRecord]) -> list[tuple[str, str, str, str]]:
    """The posts the relay makes by the rule over every item ever sent to the operator: each pending item sent by
    one of the swarm's agents or by a name of this swarm, on its ledger entry or else the page chat."""
    names = {agent.name for agent in agents}
    posts: list[tuple[str, str, str, str]] = []
    for item in box.inbox("operator"):
        sender = box.names.resolve(item.sender)
        if item.state == "pending" and (sender in names or box.names.slug_of(sender) == SLUG):
            posts.append((box.entry_of(item.id) or "chat", item.id, sender, item.text))
    return posts


def index_agrees(box: InboxStore) -> bool:
    """Whether the operator's pending index lists exactly the operator items whose state is pending."""
    pending = {item.id for item in box.inbox("operator") if item.state == "pending"}
    return {item.id for item in box.pending_items("operator")} == pending


@pytest.mark.feature("swarm-tick-host-page-relay")
def test_page_relay_matches_the_every_item_rule_over_a_mixed_inbox() -> None:
    store = swarm()
    box, items = mixed(store)
    agents = store.agents(SLUG)
    expected = every_item_rule(box, agents)
    shown_ids = [op_id for _, op_id, _, _ in expected]
    before = {item.id: box.get(item.id).state for item in items.values()}
    assert index_agrees(box)
    page = Page()
    assert delivery.relay_to_page(box, SLUG, agents, page) == 3
    assert shown_ids == [items[name].id for name in ("swarm", "departed", "answer")]
    assert page.posts == expected
    assert page.posts[-1] == ("phases/p1", items["answer"].id, "sw-master-1", "the phase is done")
    after = {item.id: box.get(item.id).state for item in items.values()}
    assert after == before | dict.fromkeys(shown_ids, "done")
    shown = close_reason("done", "shown on the ledger page")[1]
    assert all(box.get(item_id).reason == shown for item_id in shown_ids)
    assert index_agrees(box)
    assert delivery.relay_to_page(box, SLUG, agents, page) == 0


def relay_trips(closed: int) -> tuple[int, int, list[str]]:
    """Relay two pending swarm items next to ``closed`` closed items, with the pending index built before the first
    send as on a live swarm, answering the count shown, the Redis round trips of the relay and the texts posted."""
    from redis.client import Pipeline

    store = swarm()
    box = InboxStore(store.redis)
    box.pending_items("operator")
    for number in range(closed):
        item = box.send(("sw-eng-1", "someone-else")[number % 2], "operator", f"closed note {number}")
        box.close(item.id, "operator", ("done", "cancel")[number % 2], "settled")
    box.send("sw-eng-1", "operator", "the slow job is fixed")
    box.send("sw-eng-2", "operator", "the docs are merged")
    agents = store.agents(SLUG)
    page = Page()
    trips: list[str] = []
    direct, batched = store.redis.execute_command, Pipeline.execute

    def command(*args: Any, **kwargs: Any) -> Any:
        trips.append(str(args[0]))
        return direct(*args, **kwargs)

    def pipeline(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        trips.append("pipeline")
        return batched(pipe, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store.redis, "execute_command", command)
        patch.setattr(Pipeline, "execute", pipeline)
        shown = delivery.relay_to_page(box, SLUG, agents, page)
    return shown, len(trips), [text for _, _, _, text in page.posts]


@pytest.mark.feature("swarm-tick-host-page-relay")
def test_page_relay_round_trips_do_not_grow_with_closed_operator_items() -> None:
    fresh, history = relay_trips(0), relay_trips(150)
    assert fresh[0] == 2 and fresh[2] == ["the slow job is fixed", "the docs are merged"]
    assert history == fresh
