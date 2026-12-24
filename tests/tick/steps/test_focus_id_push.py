"""The focus id push tick step sends every live master and every live agent holding no claimed task one information only
inbox item, a fixed heading over the open focused, urgent and operator ordered task ids, once per focus push period and
never before the period ends."""

import json
from argparse import Namespace
from dataclasses import replace
from importlib import import_module
from typing import Any

import pytest

from scripts.inbox.store import InboxError, InboxStore
from scripts.swarm import cli, focus_push
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick import registry
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.adapters.fakes import fake_tools
from scripts.tick.adapters.inbox import StoreInbox
from scripts.tick.deadline import Deadline
from scripts.tick.steps import hook_domains
from tests.swarm.test_freeze import record, task
from tests.swarm.test_order_check import ORDER, ledger_doc

SLUG = "sw"
MINUTE = 60_000
START = 1_800_000_000_000
EFFECTS = frozenset({"coordination", "inbox"})
LIVE = ("engineer@one", "engineer@two")
HEADING = "Focused, urgent and operator ordered task ids. A seat holding a claimed task keeps working it."


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    for name in LIVE:
        found.put_agent(SLUG, AgentRecord(name, "eng", ""))
    found.put_agent(SLUG, AgentRecord("engineer@gone", "eng", "t2", state="finished"))
    found.put_agent(SLUG, AgentRecord("engineer@ended", "eng", "t3", state="ended"))
    return found


def focused_doc() -> dict[str, Any]:
    """A ledger whose focus admits t1, with t2 urgent, t3 under an operator order, t4 plain and t5 urgent but done."""
    tasks = [
        task("t1", phase="p2"),
        task("t2", phase="p2", rank="urgent"),
        task("t3"),
        task("t4", phase="p2"),
        task("t5", phase="p2", rank="urgent", state="done"),
    ]
    return ledger_doc(tasks, record("tasks/t1", "focus"), p1=ORDER)


def _step() -> Any:
    import_module("scripts.tick.steps.focus_push")
    return {step.name: step for step in registry.steps()}["focus id push"]


def run(
    store: RedisStore,
    doc: dict[str, Any],
    at: int,
    monkeypatch: pytest.MonkeyPatch,
    deadline: Deadline | None = None,
    box: dict[str, Any] | None = None,
) -> list[str]:
    """One pass of the registered step at time ``at`` over the ledger ``doc``, its ports over the store, holding what
    it raises in ``box``."""
    monkeypatch.setattr(cli, "now_ms", lambda: at)
    ports = replace(
        fake_tools(),
        coordination=StoreCoordination(store, SLUG, "test"),
        inbox=StoreInbox(InboxStore(store.redis), f"tick@{SLUG}"),
    )
    state = {
        "store": store,
        "slug": SLUG,
        "doc": doc,
        "tools": ports.for_effects(EFFECTS),
        "deadline": deadline or Deadline.after(5),
        "box": {} if box is None else box,
    }
    found: list[str] = _step().call(None, state.__getitem__)
    return found


def texts(store: RedisStore, name: str) -> list[tuple[str, bool]]:
    return [(item.text, item.fyi) for item in InboxStore(store.redis).inbox(name)]


def body(found: str) -> str:
    return f"{HEADING}\n{found}"


@pytest.mark.feature("swarm-focus-id-push")
def test_focus_id_push() -> None:
    """The focus id push step registers in group wrapper phases on the slow lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper phases",
        "slow",
        "swarm-focus-id-push",
        frozenset({"coordination", "inbox"}),
    )
    assert (found.reads, found.interval_s) == (hook_domains("doc"), 60)


@pytest.mark.feature("swarm-focus-id-push")
def test_each_live_unclaimed_agent_gets_one_information_only_item_holding_the_headed_ids(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = run(store, focused_doc(), START, monkeypatch)
    assert len(lines) == 2
    for name in LIVE:
        assert texts(store, name) == [(body("t1 t2 t3"), True)]
    assert texts(store, "engineer@gone") == texts(store, "engineer@ended") == []


@pytest.mark.feature("swarm-focus-id-push")
def test_masters_and_unclaimed_agents_get_the_headed_ids_and_claimed_agents_keep_working(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.put_agent(SLUG, AgentRecord("master@sw", "master", "master"))
    store.put_agent(SLUG, AgentRecord("engineer@claimed", "eng", "t4"))
    lines = run(store, focused_doc(), START, monkeypatch)
    assert texts(store, "master@sw") == [(body("t1 t2 t3"), True)]
    assert texts(store, "engineer@claimed") == []
    assert sorted(lines) == sorted(f"pushed the focus ids to {name}" for name in (*LIVE, "master@sw"))


@pytest.mark.feature("swarm-focus-id-push")
def test_an_inbox_refusal_for_one_agent_leaves_the_next_agents_their_push(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = InboxStore.send

    def refusing(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        if address == "engineer@one":
            raise InboxError("refused")
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", refusing)
    lines = run(store, focused_doc(), START, monkeypatch)
    assert "could not push the focus ids to engineer@one: refused" in lines
    assert texts(store, "engineer@one") == []
    assert texts(store, "engineer@two") == [(body("t1 t2 t3"), True)]


@pytest.mark.feature("swarm-focus-id-push")
def test_no_send_starts_once_the_step_deadline_expires_during_a_send(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    assert [len(texts(store, name)) for name in LIVE] == [1, 0]


@pytest.mark.feature("swarm-focus-id-push")
def test_a_fresh_tick_resumes_the_same_push_without_repeating_delivered_recipients(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    assert [len(texts(store, name)) for name in LIVE] == [1, 0]

    monkeypatch.setattr(InboxStore, "send", send)
    run(store, {"tasks": []}, START + MINUTE, monkeypatch)
    assert [texts(store, name) for name in LIVE] == [[(body("t1 t2 t3"), True)]] * 2
    assert [[item.ref for item in InboxStore(store.redis).inbox(name)] for name in LIVE] == [
        [f"focus-push:{START}"],
        [f"focus-push:{START}"],
    ]
    run(store, focused_doc(), START + 2 * MINUTE, monkeypatch)
    assert [len(texts(store, name)) for name in LIVE] == [1, 1]


@pytest.mark.feature("swarm-focus-id-push")
def test_a_deadline_expiring_during_the_cadence_checkpoint_keeps_all_recipients(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    mark = StoreCoordination.mark

    def slow(self: StoreCoordination, name: str, value: object, *, deadline: Deadline) -> bool:
        result = mark(self, name, value, deadline=deadline)
        if name == "focus-push":
            clock[0] = 10.0
        return result

    monkeypatch.setattr(StoreCoordination, "mark", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    assert [len(texts(store, name)) for name in LIVE] == [0, 0]

    monkeypatch.setattr(StoreCoordination, "mark", mark)
    run(store, {"tasks": []}, START + MINUTE, monkeypatch)
    assert [texts(store, name) for name in LIVE] == [[(body("t1 t2 t3"), True)]] * 2
    assert [[item.ref for item in InboxStore(store.redis).inbox(name)] for name in LIVE] == [
        [f"focus-push:{START}"],
        [f"focus-push:{START}"],
    ]
    run(store, focused_doc(), START + 2 * MINUTE, monkeypatch)
    assert [len(texts(store, name)) for name in LIVE] == [1, 1]


@pytest.mark.feature("swarm-focus-id-push")
def test_a_deadline_expiring_between_two_sends_leaves_the_pass_successful_and_the_rest_for_the_next(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    clock = [0.0]
    box: dict[str, Any] = {}
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    lines = run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]), box)
    assert box == {}
    assert lines == ["left focus id push unfinished: its deadline expired; the next pass resumes it"]
    assert capsys.readouterr().err == f"{lines[0]}\n"
    assert [len(texts(store, name)) for name in LIVE] == [1, 0]
    monkeypatch.setattr(InboxStore, "send", send)
    run(store, {"tasks": []}, START + MINUTE, monkeypatch)
    assert [texts(store, name) for name in LIVE] == [[(body("t1 t2 t3"), True)]] * 2


@pytest.mark.feature("swarm-focus-id-push")
@pytest.mark.parametrize("last_write", [2, 3])
def test_a_deadline_expiring_between_the_kept_push_write_and_the_send_loses_no_recipient(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, last_write: int
) -> None:
    clock = [0.0]
    writes: list[object] = []
    mark = StoreCoordination.mark

    def slow(self: StoreCoordination, name: str, value: object, *, deadline: Deadline) -> bool:
        result = mark(self, name, value, deadline=deadline)
        if name == "focus-push-pending":
            writes.append(value)
            if len(writes) == last_write:
                clock[0] = 10.0
        return result

    monkeypatch.setattr(StoreCoordination, "mark", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    assert [len(texts(store, name)) for name in LIVE] == [last_write - 2, 0]
    monkeypatch.setattr(StoreCoordination, "mark", mark)
    run(store, {"tasks": []}, START + MINUTE, monkeypatch)
    run(store, {"tasks": []}, START + 2 * MINUTE, monkeypatch)
    assert [texts(store, name) for name in LIVE] == [[(body("t1 t2 t3"), True)]] * 2
    assert store.redis.get(store.key(SLUG, "focus-push-pending")) is None


@pytest.mark.feature("swarm-focus-id-push")
@pytest.mark.parametrize("error", [RuntimeError("down"), TimeoutError("no answer")])
def test_an_error_of_the_push_with_time_left_still_fails_the_pass(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    box: dict[str, Any] = {}

    def failing(self: InboxStore, *args: Any, **fields: Any) -> Any:
        raise error

    monkeypatch.setattr(InboxStore, "send", failing)
    assert run(store, focused_doc(), START, monkeypatch, box=box) == []
    assert box["raised"] is error


@pytest.mark.feature("swarm-focus-id-push")
def test_an_empty_roster_does_not_hold_future_pushes_for_agents_that_join(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in LIVE:
        store.put_agent(SLUG, AgentRecord(name, "eng", "t1", state="finished"))
    assert run(store, focused_doc(), START, monkeypatch) == []

    joined = "engineer@joined"
    store.put_agent(SLUG, AgentRecord(joined, "eng", ""))
    run(store, focused_doc(), START + 60 * MINUTE, monkeypatch)
    assert texts(store, joined) == [(body("t1 t2 t3"), True)]
    assert [item.ref for item in InboxStore(store.redis).inbox(joined)] == [f"focus-push:{START + 60 * MINUTE}"]


@pytest.mark.feature("swarm-focus-id-push")
def test_nothing_is_sent_before_the_period_ends_and_one_more_item_once_it_has(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = focused_doc()
    run(store, doc, START, monkeypatch)
    assert run(store, doc, START + 59 * MINUTE, monkeypatch) == []
    assert all(len(texts(store, name)) == 1 for name in LIVE)
    assert len(run(store, doc, START + 60 * MINUTE, monkeypatch)) == 2
    assert all(len(texts(store, name)) == 2 for name in LIVE)


@pytest.mark.feature("swarm-focus-id-push")
def test_each_push_carries_a_ref_of_its_own_push_time(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = focused_doc()
    run(store, doc, START, monkeypatch)
    run(store, doc, START + 60 * MINUTE, monkeypatch)
    refs = sorted(item.ref for item in InboxStore(store.redis).inbox("engineer@one"))
    assert refs == [f"focus-push:{START}", f"focus-push:{START + 60 * MINUTE}"]


@pytest.mark.feature("swarm-focus-id-push")
def test_a_pass_run_without_ports_pushes_nothing(store: RedisStore) -> None:
    state = {"store": store, "slug": SLUG, "doc": focused_doc(), "tools": None, "box": {}}
    assert _step().call(None, state.__getitem__) == []
    assert all(texts(store, name) == [] for name in LIVE)


@pytest.mark.feature("swarm-focus-id-push")
def test_the_period_follows_the_focus_push_minutes_setting(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.update(SLUG, **{"focus_push_minutes": 30})
    doc = focused_doc()
    run(store, doc, START, monkeypatch)
    assert run(store, doc, START + 29 * MINUTE, monkeypatch) == []
    assert len(run(store, doc, START + 30 * MINUTE, monkeypatch)) == 2


@pytest.mark.feature("swarm-focus-id-push")
def test_a_zero_setting_turns_the_push_off(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    store.update(SLUG, **{"focus_push_minutes": 0})
    assert run(store, focused_doc(), START, monkeypatch) == []
    assert all(texts(store, name) == [] for name in LIVE)


@pytest.mark.feature("swarm-focus-id-push")
def test_a_zero_setting_stops_resuming_a_kept_push(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    monkeypatch.setattr(InboxStore, "send", send)
    store.update(SLUG, **{"focus_push_minutes": 0})
    assert run(store, focused_doc(), START + MINUTE, monkeypatch) == []
    assert [len(texts(store, name)) for name in LIVE] == [1, 0]


@pytest.mark.feature("swarm-focus-id-push")
def test_turning_the_push_back_on_sends_no_ids_kept_while_it_was_off(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    monkeypatch.setattr(InboxStore, "send", send)
    store.update(SLUG, **{"focus_push_minutes": 0})
    assert run(store, focused_doc(), START + MINUTE, monkeypatch) == []
    assert store.redis.get(store.key(SLUG, "focus-push-pending")) is None
    store.update(SLUG, **{"focus_push_minutes": 60})
    assert run(store, focused_doc(), START + 2 * MINUTE, monkeypatch) == []
    assert texts(store, "engineer@two") == []
    assert len(run(store, ledger_doc([task("t6", rank="urgent")]), START + 60 * MINUTE, monkeypatch)) == 2
    assert texts(store, "engineer@one") == [(body("t1 t2 t3"), True), (body("t6"), True)]
    assert texts(store, "engineer@two") == [(body("t6"), True)]


@pytest.mark.feature("swarm-focus-id-push")
def test_swarm_set_off_then_on_with_no_pass_between_sends_no_kept_ids(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    monkeypatch.setattr(InboxStore, "send", send)
    cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=0"]))
    cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=60"]))
    assert run(store, focused_doc(), START + 2 * MINUTE, monkeypatch) == []
    assert texts(store, "engineer@two") == []


@pytest.mark.feature("swarm-focus-id-push")
def test_a_zero_set_between_the_period_read_and_the_new_push_write_keeps_no_push(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send
    marked = StoreCoordination.marked

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    def turned_off(self: StoreCoordination, name: str, *, deadline: Deadline) -> str | None:
        if name == "focus-push":
            cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=0"]))
        return marked(self, name, deadline=deadline)

    monkeypatch.setattr(InboxStore, "send", slow)
    monkeypatch.setattr(StoreCoordination, "marked", turned_off)
    assert run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0])) == []
    monkeypatch.setattr(InboxStore, "send", send)
    monkeypatch.setattr(StoreCoordination, "marked", marked)
    cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=60"]))
    run(store, ledger_doc([task("t6", rank="urgent")]), START + 2 * MINUTE, monkeypatch)
    assert [texts(store, name) for name in LIVE] == [[(body("t6"), True)]] * 2


@pytest.mark.feature("swarm-focus-id-push")
def test_a_zero_set_during_a_push_stops_the_remaining_sends(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    send = InboxStore.send

    def turning_off(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        sent = send(self, sender, address, text, **fields)
        cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=0"]))
        return sent

    monkeypatch.setattr(InboxStore, "send", turning_off)
    assert run(store, focused_doc(), START, monkeypatch) == ["pushed the focus ids to engineer@one"]
    assert texts(store, "engineer@one") == [(body("t1 t2 t3"), True)]
    assert texts(store, "engineer@two") == []
    assert store.redis.get(store.key(SLUG, "focus-push-pending")) is None


@pytest.mark.feature("swarm-focus-id-push")
def test_a_zero_period_stored_without_the_off_mark_during_a_push_stops_the_remaining_sends(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = InboxStore.send

    def turning_off(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        sent = send(self, sender, address, text, **fields)
        store.update(SLUG, **{"focus_push_minutes": 0})
        return sent

    monkeypatch.setattr(InboxStore, "send", turning_off)
    assert run(store, focused_doc(), START, monkeypatch) == ["pushed the focus ids to engineer@one"]
    assert texts(store, "engineer@two") == []
    assert store.redis.get(store.key(SLUG, "focus-push-off")) is None
    assert store.redis.get(store.key(SLUG, "focus-push-pending")) is None


@pytest.mark.feature("swarm-focus-id-push")
def test_an_off_then_on_set_during_a_push_sends_no_old_ids_to_the_remaining_agents(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.put_agent(SLUG, AgentRecord("engineer@three", "eng", ""))
    send = InboxStore.send
    cycled: list[str] = []

    def cycling(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        sent = send(self, sender, address, text, **fields)
        if not cycled:
            cycled.append(address)
            cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=0"]))
            cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=60"]))
        return sent

    monkeypatch.setattr(InboxStore, "send", cycling)
    assert run(store, focused_doc(), START, monkeypatch) == ["pushed the focus ids to engineer@one"]
    assert [texts(store, name) for name in ("engineer@two", "engineer@three")] == [[], []]
    assert store.redis.get(store.key(SLUG, "focus-push-pending")) is None
    monkeypatch.setattr(InboxStore, "send", send)
    assert run(store, focused_doc(), START + 2 * MINUTE, monkeypatch) == []
    assert [texts(store, name) for name in ("engineer@two", "engineer@three")] == [[], []]


@pytest.mark.feature("swarm-focus-id-push")
def test_an_off_then_on_set_before_a_kept_push_write_lands_resumes_no_old_ids(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send
    mark = StoreCoordination.mark
    writes: list[object] = []

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    def cycling(self: StoreCoordination, name: str, value: object, *, deadline: Deadline) -> bool:
        if name == "focus-push-pending" and value is not None:
            writes.append(value)
            if len(writes) == 2:
                cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=0"]))
                cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=60"]))
        return mark(self, name, value, deadline=deadline)

    monkeypatch.setattr(InboxStore, "send", slow)
    monkeypatch.setattr(StoreCoordination, "mark", cycling)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    assert [len(texts(store, name)) for name in LIVE] == [1, 0]
    monkeypatch.setattr(InboxStore, "send", send)
    monkeypatch.setattr(StoreCoordination, "mark", mark)
    assert run(store, focused_doc(), START + MINUTE, monkeypatch) == []
    assert texts(store, "engineer@two") == []
    run(store, ledger_doc([task("t6", rank="urgent")]), START + 60 * MINUTE, monkeypatch)
    assert texts(store, "engineer@two") == [(body("t6"), True)]


@pytest.mark.feature("swarm-focus-id-push")
def test_a_push_started_after_an_off_then_on_set_resumes_its_remaining_agents(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=0"]))
    cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=60"]))
    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    assert [len(texts(store, name)) for name in LIVE] == [1, 0]
    monkeypatch.setattr(InboxStore, "send", send)
    lines = run(store, {"tasks": []}, START + MINUTE, monkeypatch)
    assert lines == [f"pushed the focus ids to {name}" for name in LIVE]
    assert [texts(store, name) for name in LIVE] == [[(body("t1 t2 t3"), True)]] * 2


@pytest.mark.feature("swarm-focus-id-push")
def test_a_kept_push_stored_without_an_off_mark_resumes_while_the_push_was_never_off(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.redis.set(store.key(SLUG, "focus-push"), str(START))
    kept = json.dumps({"at": START, "found": ["t1"], "recipients": ["engineer@two"]})
    store.redis.set(store.key(SLUG, "focus-push-pending"), kept)
    assert run(store, focused_doc(), START + MINUTE, monkeypatch) == ["pushed the focus ids to engineer@two"]
    assert [texts(store, name) for name in LIVE] == [[], [(body("t1"), True)]]
    assert store.redis.get(store.key(SLUG, "focus-push-pending")) is None


@pytest.mark.feature("swarm-focus-id-push")
def test_a_resumed_push_skips_an_agent_that_claimed_a_task_since_the_push_began(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.redis.set(store.key(SLUG, "focus-push"), str(START))
    kept = json.dumps({"at": START, "found": ["t1"], "recipients": list(LIVE)})
    store.redis.set(store.key(SLUG, "focus-push-pending"), kept)
    store.put_agent(SLUG, AgentRecord("engineer@one", "eng", "t4"))
    assert run(store, focused_doc(), START + MINUTE, monkeypatch) == ["pushed the focus ids to engineer@two"]
    assert [texts(store, name) for name in LIVE] == [[], [(body("t1"), True)]]
    assert store.redis.get(store.key(SLUG, "focus-push-pending")) is None


@pytest.mark.feature("swarm-focus-id-push")
def test_a_kept_push_keeps_the_three_fields_the_release_before_reads_and_its_off_mark_beside_it(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=0"]))
    cli.cmd_set(store, Namespace(slug=SLUG, pairs=["focus-push-minutes=60"]))
    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    kept = store.redis.get(store.key(SLUG, "focus-push-pending"))
    assert kept is not None
    assert focus_push.PendingPush(**json.loads(kept)) == focus_push.PendingPush(START, ["t1", "t2", "t3"], list(LIVE))
    assert store.redis.get(store.key(SLUG, "focus-push-pending-off")) == "1"


@pytest.mark.feature("swarm-focus-id-push")
def test_a_kept_push_older_than_one_period_is_discarded_for_the_current_ids(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    monkeypatch.setattr(InboxStore, "send", send)
    assert len(run(store, ledger_doc([task("t6", rank="urgent")]), START + 60 * MINUTE, monkeypatch)) == 2
    assert texts(store, "engineer@one") == [(body("t1 t2 t3"), True), (body("t6"), True)]
    assert texts(store, "engineer@two") == [(body("t6"), True)]


@pytest.mark.feature("swarm-focus-id-push")
def test_an_old_kept_push_is_dropped_while_no_task_is_focused_urgent_or_ordered(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [0.0]
    send = InboxStore.send

    def slow(self: InboxStore, sender: str, address: str, text: str, **fields: Any) -> Any:
        clock[0] = 10.0
        return send(self, sender, address, text, **fields)

    monkeypatch.setattr(InboxStore, "send", slow)
    run(store, focused_doc(), START, monkeypatch, Deadline(5.0, lambda: clock[0]))
    monkeypatch.setattr(InboxStore, "send", send)
    assert run(store, ledger_doc([task("t4")]), START + 60 * MINUTE, monkeypatch) == []
    assert texts(store, "engineer@two") == []
    assert store.redis.get(store.key(SLUG, "focus-push-pending")) is None


@pytest.mark.feature("swarm-focus-id-push")
def test_no_item_is_sent_while_no_task_is_focused_urgent_or_ordered(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run(store, ledger_doc([task("t1"), task("t2", state="done", rank="urgent")]), START, monkeypatch) == []
    assert all(texts(store, name) == [] for name in LIVE)
    assert len(run(store, focused_doc(), START + MINUTE, monkeypatch)) == 2


@pytest.mark.feature("swarm-focus-id-push")
def test_the_push_time_is_kept_before_the_items_go_out_and_a_lost_one_starts_a_new_push(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = focused_doc()
    run(store, doc, START, monkeypatch)
    assert store.redis.get(store.key(SLUG, "focus-push")) == str(START)
    store.redis.delete(store.key(SLUG, "focus-push"))
    assert len(run(store, doc, START + MINUTE, monkeypatch)) == 2
    assert all(len(texts(store, name)) == 2 for name in LIVE)
