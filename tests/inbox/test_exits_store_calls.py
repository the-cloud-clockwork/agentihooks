import json
from contextlib import nullcontext

import pytest

from scripts.inbox import exits, store_calls
from scripts.swarm import timing
from tests.inbox.test_exits_together import fleet_of, leave, seated

pytestmark = pytest.mark.unit


@pytest.mark.feature("exits-sweep-store-attribution")
@pytest.mark.parametrize("observe", [False, True])
def test_attribution_preserves_mail_outcomes_and_request_totals(observe: bool) -> None:
    redis, store, inbox = fleet_of()
    name = seated(store, "eng-1@sw")
    own = inbox.send("sender", name, "own mail")
    taken = inbox.send("sender", "eng-1@sw", "seat mail")
    inbox.deliver(taken.id, name)
    leave(store, name)
    count = store_calls.Count()
    before = redis.server.requests
    with store_calls.into(count) if observe else nullcontext():
        assert exits.sweep(inbox, "sw", store, dict) == []
    requests = redis.server.requests - before
    assert requests == 91
    assert count.calls == (93 if observe else 0)
    assert [(item.id, item.state) for item in inbox.open_items("eng-1@sw")] == [
        (own.id, "pending"),
        (taken.id, "pending"),
    ]
    assert [row["state"] for row in inbox.history(own.id)] == ["pending", "pending"]
    assert [row["state"] for row in inbox.history(taken.id)] == ["pending", "delivered", "pending"]


@pytest.mark.feature("exits-sweep-store-attribution")
def test_finished_sweep_attributes_requests_to_each_function_and_address(capsys: pytest.CaptureFixture[str]) -> None:
    _, store, inbox = fleet_of()
    names = [seated(store, f"eng-{at}@sw") for at in (1, 2)]
    for at, name in enumerate(names, 1):
        for _ in range(at):
            inbox.send("sender", name, "private message body must never be logged")
        taken = inbox.send("sender", f"eng-{at}@sw", "seat mail")
        inbox.deliver(taken.id, name)
        leave(store, name)
    with timing.tick("sw"), timing.step("scripts.inbox.exits.sweep"):
        assert exits.sweep(inbox, "sw", store, dict) == []
    output = capsys.readouterr().err
    row = next(json.loads(line) for line in output.splitlines() if json.loads(line).get("phase") == "finished")
    parts = row["store_parts"]
    first = parts[f"exits:_settle_world:controller:{names[0]}"]
    second = parts[f"exits:_settle_world:controller:{names[1]}"]
    assert 0 < first["calls"] < second["calls"] <= row["store_calls"]
    for seat in ("eng-1@sw", "eng-2@sw"):
        taken = parts[f"exits:_settle_taken:controller:{seat}"]
        held = parts[f"exits:_settle_taken_seat_mail:controller:{seat}"]
        assert 0 < taken["calls"] <= held["calls"]
        assert 0 <= taken["seconds"] <= held["seconds"] <= row["store_s"]
    assert "private message body" not in output


@pytest.mark.feature("exits-sweep-store-attribution")
def test_failed_mail_scope_keeps_actual_requests_and_restores_the_parent() -> None:
    _, _, inbox = fleet_of()
    parent = store_calls.Count()
    with store_calls.into(parent):
        with pytest.raises(RuntimeError, match="failed"):
            with exits._mail_calls(inbox, "eng-1@sw", "probe"):
                inbox.open_items("eng-1@sw")
                raise RuntimeError("failed")
        assert store_calls.CURRENT.get() is parent
    seconds, calls = parent.parts["exits:probe:controller:eng-1@sw"]
    assert calls == parent.calls > 0
    assert seconds == parent.seconds


@pytest.mark.feature("exits-sweep-store-attribution")
def test_pool_return_is_attributed_and_operator_mail_stays_with_its_master() -> None:
    from tests.inbox.test_pool import FRONT, _masters

    _, store, inbox = fleet_of()
    _masters(store, 2)
    store.redis.hset(inbox.names.key("name", "sw-master-1"), mapping={"type": "master"})
    work = inbox.send("swarm", FRONT, "pool work")
    operator = inbox.send("operator", FRONT, "operator work")
    for item in (work, operator):
        inbox.deliver(item.id, "sw-master-1")
        inbox.confirm(item.id, "sw-master-1")
    count = store_calls.Count()
    with store_calls.into(count):
        exits.settle(inbox, "sw-master-1", FRONT, "handed off its seat")
    assert count.parts[f"exits:_return_pool_mail:controller:{FRONT}"][1] > 0
    assert inbox.get(work.id).state == "pending"
    assert (inbox.get(operator.id).address, inbox.get(operator.id).state) == (FRONT, "confirmed")


@pytest.mark.feature("exits-sweep-store-attribution")
def test_world_moves_are_attributed_to_the_source_world_and_seat() -> None:
    from scripts.inbox.store import InboxStore

    _, store, inbox = fleet_of("m1", "m2")
    old = seated(store, "eng-1@sw", "m1")
    source = InboxStore(store.redis, world="m1")
    item = source.send("sender", "eng-1@sw", "waiting work")
    previous = leave(store, old)
    name = seated(store, "eng-1@sw", "m2", previous)
    count = store_calls.Count()
    with store_calls.into(count):
        assert exits.sweep(inbox, "sw", store, dict) == []
    assert count.parts["exits:_move_world_mail:m1:eng-1@sw"][1] > 0
    assert count.parts[f"exits:_settle_world:m1:{old}"][1] > 0
    target = InboxStore(store.redis, world="m2")
    assert [(found.id, found.state) for found in target.open_mail(name)] == [(item.id, "pending")]
    assert source.open_items("eng-1@sw") == []


@pytest.mark.feature("exits-sweep-store-attribution")
@pytest.mark.parametrize("part", ["", "commit"])
def test_other_steps_keep_their_record_shape_without_exit_attribution(
    capsys: pytest.CaptureFixture[str], part: str
) -> None:
    with timing.tick("sw"), timing.step("other"):
        with store_calls.request():
            if part:
                with store_calls.part(part):
                    pass
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    row = next(row for row in rows if row.get("phase") == "finished")
    assert row["store_calls"] == 1
    assert "store_parts" not in row


@pytest.mark.feature("exits-sweep-store-attribution")
@pytest.mark.parametrize("beside", [False, True])
def test_sweep_phases_account_for_its_requests_separately_from_concurrent_work(
    capsys: pytest.CaptureFixture[str], beside: bool
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    _, store, inbox = fleet_of("m1", "m2")
    for at, world in enumerate(("m1", "m2"), 1):
        name = seated(store, f"eng-{at}@sw", world)
        home = inbox.home_store(name)
        home.send("sender", name, "own work")
        held = home.send("sender", f"eng-{at}@sw", "seat work")
        home.deliver(held.id, name)
        leave(store, name)

    def background_request() -> None:
        with store_calls.request():
            pass

    with timing.tick("sw"), timing.step("scripts.inbox.exits.sweep"):
        if beside:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(copy_context().run, background_request).result()
        assert exits.sweep(inbox, "sw", store, dict) == []
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    row = next(row for row in rows if row.get("phase") == "finished")
    phases = {key: value for key, value in row["store_parts"].items() if key.startswith("exits:sweep.phase.")}
    assert sum(value["calls"] for value in phases.values()) == row["store_in_row"]
    assert row["store_calls"] == row["store_in_row"] + int(beside)
    assert 0 < row["store_in_row_s"] <= row["store_s"]
    for phase in ("discover", "listing", "live_agents", "quiet", "settle", "seat_sweep"):
        assert any(key.startswith(f"exits:sweep.phase.{phase}:") for key in phases)
    for world in ("m1", "m2"):
        assert row["store_parts"][f"exits:sweep.seats.open_mail:{world}:sw"]["calls"] > 0
