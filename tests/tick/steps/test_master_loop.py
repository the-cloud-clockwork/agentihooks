"""The master loop tick step sends the master seat one durable inbox item per twenty minute window, with a fixed
identity per swarm and window, and marks the window sent only once the inbox store holds that item."""

import json
from argparse import Namespace
from dataclasses import replace
from importlib import import_module
from typing import Any

import pytest

from scripts.hive import join_report
from scripts.inbox.store import InboxError, InboxStore, Item
from scripts.swarm import cli, master_loop
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick import registry
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.adapters.fakes import FakeInbox, fake_tools
from scripts.tick.adapters.inbox import StoreInbox
from scripts.tick.deadline import Deadline
from scripts.tick.steps import DeclaredBox, declared_keys, hook_domains, pass_domains

SLUG = "sw"
OTHER = "sw2"
MINUTE = 60_000
START = 1_800_000_000_000
WINDOW = master_loop.WINDOW_MS
EFFECTS = frozenset({"coordination", "inbox"})
URL = "https://github.com/o/r/pull/1"
OWNED = "https://github.com/o/r/pull/2"
HIVED = "engineer@hive"
DOC = {
    "tasks": [{"id": "t1", "lane": "eng", "state": "pr", "rank": "urgent", "claimed_by": "engineer@one", "pr_url": URL}]
}
GREEN = PullRequest("OPEN", None, None, False, resolved=True)
VIEW = Namespace(snapshots={URL: GREEN})


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    for slug in (SLUG, OTHER):
        found.create(SwarmConfig(slug, "/repo", max_eng=1, max_ci=1))
    return found


def _step() -> Any:
    import_module("scripts.tick.steps.master_loop")
    return {step.name: step for step in registry.steps()}["master loop"]


def run(
    store: RedisStore,
    at: int,
    monkeypatch: pytest.MonkeyPatch,
    slug: str = SLUG,
    box: dict[str, Any] | None = None,
    view: object = VIEW,
    extra: dict[str, Any] | None = None,
) -> list[str]:
    """One pass of the registered step at time ``at`` for swarm ``slug``, its ports over the store, with the pass
    values in ``extra`` replacing the defaults."""
    monkeypatch.setattr(cli, "now_ms", lambda: at)
    step = _step()
    ports = replace(
        fake_tools(),
        coordination=StoreCoordination(store, slug, "test"),
        inbox=StoreInbox(InboxStore(store.redis), f"tick@{slug}"),
    )
    state = {
        "store": store,
        "slug": slug,
        "doc": DOC,
        "agents": store.agents(slug),
        "view": view,
        "tools": ports.for_effects(EFFECTS),
        "deadline": Deadline.after(5),
        "box": DeclaredBox(
            {"live": {"engineer@one"}} if box is None else box, "master loop", declared_keys(step.reads)
        ),
        **(extra or {}),
    }
    found: list[str] = step.call(None, state.__getitem__)
    return found


def items(store: RedisStore, slug: str = SLUG, seat: str = "master") -> list[Item]:
    return InboxStore(store.redis).inbox(f"{seat}@{slug}")


def marked(store: RedisStore, slug: str = SLUG) -> str | None:
    return store.redis.get(store.key(slug, master_loop.MARK))


@pytest.mark.feature("master-loop-seat-inbox")
def test_master_loop() -> None:
    """The master loop step registers in group wrapper events on the tick lane with its feature, ports, reads and
    its needs on the tick view and the live agents step, every two minutes."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper events",
        "tick",
        "master-loop-seat-inbox",
        frozenset({"coordination", "inbox"}),
    )
    assert (found.needs, found.reads, found.interval_s) == (
        frozenset({"tick view", "live agents"}),
        pass_domains("agents", "live", "view") | hook_domains("doc"),
        120,
    )


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_store_inbox_writes_an_identified_item_once_and_answers_the_held_item_on_a_repeat(
    store: RedisStore,
) -> None:
    port = StoreInbox(InboxStore(store.redis), f"tick@{SLUG}")
    first = port.send(f"master@{SLUG}", "duties", deadline=Deadline.after(5), ref="r1", item_id="abc")
    again = port.send(f"master@{SLUG}", "later", deadline=Deadline.after(5), ref="r2", item_id="abc")
    assert isinstance(first, Item) and isinstance(again, Item)
    assert (again.id, again.ref, again.text) == ("abc", "r1", "duties") == (first.id, first.ref, first.text)
    assert [item.id for item in items(store)] == ["abc"]


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_store_inbox_keeps_the_information_only_mark_on_an_identified_item(store: RedisStore) -> None:
    port = StoreInbox(InboxStore(store.redis), f"tick@{SLUG}")
    sent = port.send(f"master@{SLUG}", "note", deadline=Deadline.after(5), ref="r1", fyi=True, item_id="abc")
    assert isinstance(sent, Item) and sent.fyi is True
    assert [(item.id, item.fyi) for item in items(store)] == [("abc", True)]


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_fake_inbox_records_an_item_id_only_when_one_is_given() -> None:
    fake = FakeInbox()
    deadline = Deadline.after(5)
    fake.send("a", "plain", deadline=deadline)
    fake.send("a", "named", deadline=deadline, ref="r", item_id="abc")
    fake.send("a", "ref only", deadline=deadline, ref="r")
    assert [call.args for call in fake.calls] == [
        ("a", "plain"),
        ("a", "named", "r", False, "abc"),
        ("a", "ref only", "r", False),
    ]


@pytest.mark.feature("master-loop-seat-inbox")
def test_the_master_seat_gets_one_item_per_twenty_minute_window(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(store, START, monkeypatch)
    sent = items(store)
    assert [(item.address, item.id, item.ref) for item in sent] == [
        (f"master@{SLUG}", master_loop.item_id(SLUG, None), master_loop.ref(SLUG, None))
    ]
    assert sent[0].text.splitlines()[0] == master_loop.HEADER.format(slug=SLUG)
    assert f"- t1 {URL}" in sent[0].text.splitlines()
    assert marked(store) == str(START)
    for at in (START + MINUTE, START + 10 * MINUTE, START + WINDOW - 1):
        run(store, at, monkeypatch)
    assert len(items(store)) == 1
    run(store, START + WINDOW, monkeypatch)
    run(store, START + WINDOW + MINUTE, monkeypatch)
    assert [item.ref for item in items(store)] == [master_loop.ref(SLUG, None), master_loop.ref(SLUG, str(START))]
    assert marked(store) == str(START + WINDOW)


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_fresh_tick_with_a_new_live_set_inside_the_window_sends_nothing_more(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    run(store, START, monkeypatch)
    run(store, START + 5 * MINUTE, monkeypatch, box={"live": {"master@two"}})
    assert len(items(store)) == 1


@pytest.mark.feature("master-loop-seat-inbox")
def test_each_swarm_keeps_its_own_window_and_identity(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    run(store, START, monkeypatch)
    run(store, START + MINUTE, monkeypatch, slug=OTHER)
    run(store, START + 2 * MINUTE, monkeypatch, slug=OTHER)
    assert [item.id for item in items(store)] == [master_loop.item_id(SLUG, None)]
    assert [item.id for item in items(store, OTHER)] == [master_loop.item_id(OTHER, None)]
    assert (marked(store), marked(store, OTHER)) == (str(START), str(START + MINUTE))


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_refused_send_keeps_the_window_open_for_the_next_pass(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = InboxStore.send

    def refusing(self: InboxStore, *args: Any, **fields: Any) -> Any:
        raise InboxError("refused")

    monkeypatch.setattr(InboxStore, "send", refusing)
    lines = run(store, START, monkeypatch)
    assert (items(store), marked(store)) == ([], None)
    assert any("refused" in line for line in lines)
    monkeypatch.setattr(InboxStore, "send", send)
    run(store, START + 2 * MINUTE, monkeypatch)
    assert [item.id for item in items(store)] == [master_loop.item_id(SLUG, None)]
    assert marked(store) == str(START + 2 * MINUTE)


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_lost_answer_is_retried_into_exactly_one_item_and_a_kept_mark(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = InboxStore.send

    def lost(self: InboxStore, *args: Any, **fields: Any) -> Any:
        send(self, *args, **fields)
        raise TimeoutError("tool deadline expired")

    monkeypatch.setattr(InboxStore, "send", lost)
    run(store, START, monkeypatch)
    assert (len(items(store)), marked(store)) == (1, None)
    monkeypatch.setattr(InboxStore, "send", send)
    run(store, START + 2 * MINUTE, monkeypatch)
    run(store, START + 4 * MINUTE, monkeypatch)
    assert [item.id for item in items(store)] == [master_loop.item_id(SLUG, None)]
    assert marked(store) == str(START + 2 * MINUTE)


@pytest.mark.feature("master-loop-confirms-pooled-item")
@pytest.mark.parametrize(
    ("seats", "holder"),
    [
        (("master",), "master"),
        (("master", "master-2"), "master-2"),
        (("master", "master-2", "slave-2"), "slave-2"),
    ],
)
@pytest.mark.parametrize("closed", [False, True])
def test_a_retry_confirms_the_item_the_pool_gave_another_master_once_and_the_next_window_still_sends(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, seats: tuple[str, ...], holder: str, closed: bool
) -> None:
    for number, seat in enumerate(seats, 1):
        lane = seat.partition("-")[0]
        name = f"{SLUG}-{lane}-{number}"
        store.put_agent(SLUG, AgentRecord(name, lane, lane, seat=f"{seat}@{SLUG}", state="working"))
        store.seats.occupy(f"{seat}@{SLUG}", name, at=1)
    inbox = InboxStore(store.redis)
    inbox.send("swarm", f"master@{SLUG}", "an earlier item, so the pool turns to the second master")
    first = master_loop.item_id(SLUG, None)
    send = InboxStore.send

    def lost(self: InboxStore, *args: Any, **fields: Any) -> Any:
        send(self, *args, **fields)
        raise TimeoutError("tool deadline expired")

    def duties() -> list[str]:
        held = [item for seat in seats for item in items(store, SLUG, seat)]
        return sorted(item.ref for item in held if item.ref.startswith(f"{SLUG}:master-loop:"))

    monkeypatch.setattr(InboxStore, "send", lost)
    run(store, START, monkeypatch)
    monkeypatch.setattr(InboxStore, "send", send)
    assert (inbox.get(first).address, marked(store)) == (f"{holder}@{SLUG}", None)
    if closed:
        inbox.close(first, f"{holder}@{SLUG}", "done", "duties handled")
    confirmed = START + 2 * MINUTE
    run(store, confirmed, monkeypatch)
    run(store, confirmed + 2 * MINUTE, monkeypatch)
    assert (duties(), marked(store)) == ([master_loop.ref(SLUG, None)], str(confirmed))
    run(store, confirmed + WINDOW, monkeypatch)
    assert duties() == sorted([master_loop.ref(SLUG, None), master_loop.ref(SLUG, str(confirmed))])


@pytest.mark.feature("master-loop-seat-inbox")
@pytest.mark.parametrize(("begun", "sent"), [(10.0, 0), (0.0, 1)])
def test_a_deadline_expiring_before_or_after_the_send_leaves_the_pass_successful_and_the_window_open(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], begun: float, sent: int
) -> None:
    clock = [begun]
    box: dict[str, Any] = {"live": {"engineer@one"}}
    send = InboxStore.send

    def slow(self: InboxStore, *args: Any, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, *args, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    lines = run(store, START, monkeypatch, box=box, extra={"deadline": Deadline(5.0, lambda: clock[0])})
    assert box == {"live": {"engineer@one"}}
    assert lines == ["left master loop unfinished: its deadline expired; the next pass resumes it"]
    assert capsys.readouterr().err == f"{lines[0]}\n"
    assert (len(items(store)), marked(store)) == (sent, None)
    monkeypatch.setattr(InboxStore, "send", send)
    run(store, START + 2 * MINUTE, monkeypatch)
    run(store, START + 4 * MINUTE, monkeypatch)
    assert [item.id for item in items(store)] == [master_loop.item_id(SLUG, None)]
    assert marked(store) == str(START + 2 * MINUTE)


@pytest.mark.feature("master-loop-seat-inbox")
@pytest.mark.parametrize("error", [RuntimeError("down"), TimeoutError("no answer")])
def test_an_error_of_the_master_loop_with_time_left_still_fails_the_pass(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    box: dict[str, Any] = {"live": {"engineer@one"}}

    def failing(self: StoreCoordination, *args: Any, **fields: Any) -> bool:
        raise error

    monkeypatch.setattr(StoreCoordination, "mark", failing)
    assert run(store, START, monkeypatch, box=box) == []
    assert box["raised"] is error


@pytest.mark.feature("master-loop-seat-inbox")
@pytest.mark.parametrize(
    ("address", "named"), [(f"master@{SLUG}", "elsewhere"), ("engineer@other", master_loop.ref(SLUG, None))]
)
def test_a_foreign_item_holding_the_identity_leaves_the_window_open(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, address: str, named: str
) -> None:
    held = master_loop.item_id(SLUG, None)
    InboxStore(store.redis).send("someone", address, "other", ref=named, item_id=held)
    lines = run(store, START, monkeypatch)
    assert marked(store) is None
    assert any(held in line for line in lines)
    assert [item.text for item in InboxStore(store.redis).inbox(address)] == ["other"]


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_pass_without_the_stall_watch_live_set_sends_nothing(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(store, START, monkeypatch, box={}) == []
    assert (items(store), marked(store)) == ([], None)


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_pass_without_the_tick_view_skips_and_keeps_the_window_open(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(store, START, monkeypatch, view=None) == ["skipped master loop: no step stored the tick view this pass"]
    assert (items(store), marked(store)) == ([], None)


@pytest.mark.feature("master-loop-seat-inbox")
def test_a_pass_without_tools_returns_no_actions(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    assert run(store, START, monkeypatch, extra={"tools": None}) == []
    assert (items(store), marked(store)) == ([], None)


@pytest.mark.feature("master-loop-seat-inbox")
@pytest.mark.parametrize(
    ("beat_at", "gone"),
    [
        (START, []),
        (
            START - 2 * join_report.HEARTBEAT_MS - 1,
            [f"5. {master_loop.SECTIONS[4]}:", f"- t2 {OWNED}, owner {HIVED}"],
        ),
    ],
)
def test_a_pass_reads_the_owner_hive_heartbeat_through_the_store_and_a_view_without_snapshots(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, beat_at: int, gone: list[str]
) -> None:
    agent = AgentRecord(HIVED, "eng", "t2", hive="hive-one", execution_id="x1", generation=1)
    report = {"agent": HIVED, "execution_id": "x1", "status": "running", "generation": 1, "heartbeat_at": beat_at}
    store.redis.hset(join_report.key("hive-one"), "x1", json.dumps(report))
    owned = {"id": "t2", "lane": "eng", "state": "pr", "claimed_by": HIVED, "pr_url": OWNED}
    run(
        store, START, monkeypatch, view=Namespace(), extra={"agents": [agent], "doc": {"tasks": [*DOC["tasks"], owned]}}
    )
    lines = items(store)[0].text.splitlines()
    assert lines[2:] == [f"2. {master_loop.SECTIONS[1]}:", "- t1 pr, owner engineer@one", *gone]


@pytest.mark.feature("master-loop-seat-inbox")
@pytest.mark.parametrize("ended", [True, False], ids=["ended", "missing"])
def test_a_pass_continues_when_its_pull_request_owner_has_no_open_report(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    agent = AgentRecord(HIVED, "eng", "t2", hive="hive-one", execution_id="x1", generation=1)
    key = join_report.ended_key("hive-one", "x1")
    report = json.dumps(
        {"agent": HIVED, "execution_id": "x1", "status": "ended", "generation": 1, "heartbeat_at": START}
    )
    if ended:
        store.redis.set(key, report)
    owned = {"id": "t2", "lane": "eng", "state": "pr", "claimed_by": HIVED, "pr_url": OWNED}
    run(
        store, START, monkeypatch, view=Namespace(), extra={"agents": [agent], "doc": {"tasks": [*DOC["tasks"], owned]}}
    )
    assert items(store)[0].text.splitlines()[2:] == [
        f"2. {master_loop.SECTIONS[1]}:",
        "- t1 pr, owner engineer@one",
        f"5. {master_loop.SECTIONS[4]}:",
        f"- t2 {OWNED}, owner {HIVED}",
    ]
    assert store.redis.hget(join_report.key("hive-one"), "x1") is None
    assert store.redis.get(key) == (report if ended else None)


def told_lines(store: RedisStore) -> list[list[str]]:
    return [item.text.splitlines()[1:] for item in items(store)]


@pytest.mark.feature("master-loop-duties-short")
def test_the_next_window_names_a_new_task_and_counts_the_unchanged_one(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = Namespace(snapshots={})
    second = {"id": "t2", "lane": "eng", "state": "open", "rank": "urgent"}
    run(store, START, monkeypatch, view=view)
    run(store, START + WINDOW, monkeypatch, view=view, extra={"doc": {"tasks": [*DOC["tasks"], second]}})
    head, urgent = "New or changed since the last message:", f"2. {master_loop.SECTIONS[1]}:"
    counted = ["Unchanged since the last message, or only counted:", f"- {master_loop.SECTIONS[1]}: 1"]
    assert told_lines(store) == [
        [head, urgent, "- t1 pr, owner engineer@one"],
        [head, urgent, "- t2 open, owner none", *counted],
    ]


@pytest.mark.feature("master-loop-duties-short")
def test_a_task_first_seen_while_a_lost_answer_is_retried_is_named_in_the_next_window(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = InboxStore.send

    def lost(self: InboxStore, *args: Any, **fields: Any) -> Any:
        send(self, *args, **fields)
        raise TimeoutError("tool deadline expired")

    later = {"doc": {"tasks": [*DOC["tasks"], {"id": "t2", "lane": "eng", "state": "open", "rank": "urgent"}]}}
    monkeypatch.setattr(InboxStore, "send", lost)
    run(store, START, monkeypatch)
    monkeypatch.setattr(InboxStore, "send", send)
    run(store, START + 2 * MINUTE, monkeypatch, extra=later)
    assert ["- t2 open, owner none" in lines for lines in told_lines(store)] == [False]
    run(store, START + 2 * MINUTE + WINDOW, monkeypatch, extra=later)
    assert ["- t2 open, owner none" in lines for lines in told_lines(store)] == [False, True]
