import json
from contextlib import nullcontext

import pytest

from scripts.inbox import store_calls
from scripts.storage.errors import Changed
from scripts.swarm import timing
from tests.inbox.test_exits_together import fleet_of
from tests.inbox.test_row_batches import seeded_history, young_connections

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("conflicts", [0, 1, 3])
@pytest.mark.feature("exits-open-index-attribution")
def test_stale_mail_records_each_rebuild_outcome_and_fallback(monkeypatch: pytest.MonkeyPatch, conflicts: int) -> None:
    redis, _, inbox = fleet_of()
    address = "eng-1@sw"
    first = inbox.send("sender", address, "private work")
    closed = inbox.send("sender", address, "closed work")
    inbox.close(closed.id, address, "done", "finished")
    second = inbox.send("sender", address, "more private work")
    rebuild = inbox._index_open
    attempts = 0

    def racing(who: str) -> list[str]:
        nonlocal attempts
        attempts += 1
        redis.get(inbox.key("open-size", who))
        if attempts <= conflicts:
            raise Changed()
        return rebuild(who)

    monkeypatch.setattr(inbox, "_index_open", racing)
    count = store_calls.Count()
    with store_calls.into(count):
        found = inbox.open_items_of([address])
    assert [item.id for item in found[address]] == [first.id, second.id]
    assert inbox.get(closed.id).state == "done"
    assert attempts == min(conflicts + 1, 3)
    for attempt in range(1, attempts + 1):
        outcome = "changed" if attempt <= conflicts else "ok"
        seconds, calls = count.parts[f"inbox:open_index.{attempt}:controller:{address}:{outcome}"]
        assert 0 < calls <= count.calls
        assert 0 <= seconds <= count.seconds
    fallback = f"inbox:open_fallback:controller:{address}:ok"
    assert (fallback in count.parts) == (conflicts == 3)
    assert 0 < count.parts[f"inbox:open_ids:controller:{address}:ok"][1] <= count.calls
    assert bool(redis.sismember(inbox.key("open-indexed"), address)) == (conflicts < 3)
    assert store_calls.CURRENT.get() is None


@pytest.mark.feature("exits-open-index-attribution")
def test_warm_mail_has_no_rebuild_and_observation_keeps_request_totals() -> None:
    totals = []
    for observe in (False, True):
        redis, _, inbox = fleet_of()
        sent = inbox.send("sender", "receiver", "private work")
        assert inbox.open_items("receiver") == [sent]
        before = redis.server.requests
        count = store_calls.Count()
        with store_calls.into(count) if observe else nullcontext():
            assert inbox.open_items("receiver") == [sent]
        totals.append(redis.server.requests - before)
        assert not any("open_index" in part or "open_fallback" in part for part in count.parts)
    assert totals[0] == totals[1]


@pytest.mark.feature("exits-open-index-attribution")
def test_transport_ramping_is_separate_from_index_contention(monkeypatch: pytest.MonkeyPatch) -> None:
    _, _, inbox = fleet_of()
    seeded_history(inbox, "receiver", 1201)
    young_connections(inbox, monkeypatch, first=50)
    count = store_calls.Count()
    with store_calls.into(count):
        assert inbox.open_items("receiver") == []
    assert count.parts["inbox:rows.ramped:controller:*:ok"][1] > 0
    assert "inbox:open_index.1:controller:receiver:ok" in count.parts
    assert not any(part.endswith(":changed") for part in count.parts)


@pytest.mark.parametrize("exiting", [False, True])
@pytest.mark.feature("exits-open-index-attribution")
def test_finished_records_show_open_read_details_only_for_exits(
    capsys: pytest.CaptureFixture[str], exiting: bool
) -> None:
    _, _, inbox = fleet_of()
    inbox.send("sender", "receiver", "private body must stay out of logs")
    with timing.tick("sw"), timing.step("scripts.inbox.exits.sweep" if exiting else "ordinary"):
        inbox.open_items("receiver")
        if exiting:
            count = store_calls.CURRENT.get()
            assert count is not None
            count.named("exits:probe:controller:receiver", 0, 0)
    output = capsys.readouterr().err
    row = next(json.loads(line) for line in output.splitlines() if json.loads(line).get("phase") == "finished")
    if exiting:
        parts = row["store_parts"]
        assert parts["inbox:open_index.1:controller:receiver:ok"]["calls"] > 0
        assert parts["inbox:open_ids:controller:receiver:ok"]["calls"] <= row["store_calls"]
    else:
        assert "store_parts" not in row
        assert "store_in_row" not in row
    assert "private body" not in output
