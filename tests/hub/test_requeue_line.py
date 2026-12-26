"""A task opened again after its hive was lost keeps its place while the hub offers the waiting tasks again."""

import json
import time
import warnings
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events import memory, nats
from scripts.events.bus import Bus, WorkQueue
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.feature_checks import offer_removed_unerased, waiting_line_kept
from scripts.hive import presence
from scripts.hub.readiness import Readiness
from scripts.swarm import fresh_proof, readiness
from tests.events import nats_server
from tests.hub.test_hive_loss import T0, advance, rig  # noqa: F401
from tests.hub.test_readiness import backend, source
from tests.swarm.test_readiness import SLUG, doc, snapshot, task

WINDOW = BusConfig().dedupe_window_ms
SLOW_PASS_MS = 58_000
LINE = 88
REBUILD_S = 5


@pytest.fixture
def waiting(rig: SimpleNamespace) -> list[dict[str, Any]]:  # noqa: F811
    """The task a lost hive gave back, ahead of three later follow ups."""
    assert rig.first.spoke.poll() == "started"
    rig.hub.run_once()
    advance(rig, T0 + presence.TTL_MS)
    assert rig.row["state"] == "open"
    lost: dict[str, Any] = {**task("task"), **rig.row, "claim_generation": 4, "follow_up": True}
    return [lost, *(task(f"later-{n}", follow_up=True) for n in range(3))]


def test_a_slow_hub_pass_keeps_the_offer_of_a_task_opened_again_after_its_hive_was_lost(
    waiting: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [T0]
    _, store, ledger = source()
    bus = memory.open_bus(BusConfig(), clock=lambda: now[0])
    hub = Readiness(cast(Bus, bus), readiness.Source(store, ledger), clock=lambda: now[0])
    queue = bus.queue(readiness.queue_name("rig", "eng"), QueuePolicy())
    withdraw, slow = memory.MemoryWorkQueue.withdraw, iter([SLOW_PASS_MS])

    def slow_once(self: memory.MemoryWorkQueue, stale: Any) -> int:
        now[0] += next(slow, 0)
        return withdraw(self, stale)

    def line() -> set[str]:
        held: set[str] = set()

        def read(event: Envelope) -> bool:
            held.add(event.key)
            return False

        queue.withdraw(read)
        return held

    monkeypatch.setattr(memory.MemoryWorkQueue, "withdraw", slow_once)
    ledger.state.return_value = doc(waiting)
    hub.poll()
    placed = now[0]
    assert placed == T0 + SLOW_PASS_MS
    ledger.state.return_value = doc([*waiting, task("urgent", rank="urgent")])
    now[0] = T0 + WINDOW
    hub.poll()
    assert line() == {"task", "later-0", "later-1", "later-2", "urgent"}
    now[0] = placed + WINDOW
    hub.poll()
    taken = [queue.take(0) for _ in range(5)]
    assert [delivery and delivery.event.key for delivery in taken] == [
        "urgent",
        "task",
        "later-0",
        "later-1",
        "later-2",
    ]
    bus.close()


def test_the_registered_check_fails_once_a_moved_offer_goes_out_under_its_own_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert fresh_proof.CHECKS["waiting-line-kept"] is waiting_line_kept.kept
    assert waiting_line_kept.kept()
    offer = memory.MemoryWorkQueue.offer

    def under_its_own_id(self: memory.MemoryWorkQueue, event: Envelope, copy: str = "") -> bool:
        return offer(self, event)

    monkeypatch.setattr(memory.MemoryWorkQueue, "offer", under_its_own_id)
    assert not waiting_line_kept.kept()


def test_a_hive_that_takes_during_a_hub_pass_gets_the_task_opened_again_not_a_later_one(
    waiting: list[dict[str, Any]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken: list[str] = []
    with backend("nats", tmp_path) as opened:
        bus = cast(Bus, opened)
        queue = bus.queue(readiness.queue_name(SLUG, "eng"), QueuePolicy())
        assert readiness.publish(bus, snapshot(doc(waiting)), T0)[0] == f"ready:{SLUG}:task:4"
        withdrawn = nats.NatsWorkQueue._withdrawn

        def take_after_the_first(self: nats.NatsWorkQueue, sequence: int, stale: Any) -> bool:
            gone = withdrawn(self, sequence, stale)
            if gone and not taken:
                delivery = queue.take(1000)
                assert delivery is not None
                taken.append(delivery.event.key)
            return gone

        monkeypatch.setattr(nats.NatsWorkQueue, "_withdrawn", take_after_the_first)
        better = snapshot(doc([*waiting, task("urgent", rank="urgent")]))
        assert f"ready:{SLUG}:urgent:0" in readiness.publish(bus, better, T0 + WINDOW)
    assert taken == ["task"]


def drained(queue: WorkQueue) -> list[str]:
    taken: list[str] = []
    while (delivery := queue.take(500)) is not None:
        taken.append(delivery.event.key)
        delivery.ack()
    return taken


@pytest.mark.feature("ready-urgent-offer-precedes-older-normal-offers")
@pytest.mark.parametrize("kind", ["memory", "nats"])
def test_a_better_task_goes_ahead_of_offers_placed_inside_the_dedupe_window_and_each_is_taken_once(
    kind: str, tmp_path: Path
) -> None:
    normal = [task("n1"), task("n2")]
    with backend(kind, tmp_path) as opened:
        bus = cast(Bus, opened)
        queue = bus.queue(readiness.queue_name(SLUG, "eng"), QueuePolicy())
        assert readiness.publish(bus, snapshot(doc(normal)), T0) == [f"ready:{SLUG}:n1:0", f"ready:{SLUG}:n2:0"]
        better = snapshot(doc([*normal, task("urgent", rank="urgent")]))
        assert readiness.publish(bus, better, T0 + 1)[0] == f"ready:{SLUG}:urgent:0"
        assert readiness.publish(bus, better, T0 + 2) == []
        assert drained(queue) == ["urgent", "n1", "n2"]
        assert readiness.publish(bus, better, T0 + 3) == []


@pytest.mark.feature("ready-urgent-offer-precedes-older-normal-offers")
def test_a_young_offer_a_hive_takes_while_the_hub_moves_it_is_not_offered_to_a_second_hive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    normal = [task("n1"), task("n2")]
    with backend("nats", tmp_path) as opened:
        bus = cast(Bus, opened)
        queue = bus.queue(readiness.queue_name(SLUG, "eng"), QueuePolicy())
        readiness.publish(bus, snapshot(doc(normal)), T0)
        withdrawn = nats.NatsWorkQueue._withdrawn
        held: list[Any] = []

        def take_before_the_move(self: nats.NatsWorkQueue, sequence: int, stale: Any) -> bool:
            def named(event: Envelope) -> bool:
                moves = stale(event)
                if moves and event.key == "n1":
                    held.append(queue.take(1000))
                return moves

            return withdrawn(self, sequence, named)

        monkeypatch.setattr(nats.NatsWorkQueue, "_withdrawn", take_before_the_move)
        better = snapshot(doc([*normal, task("urgent", rank="urgent")]))
        placed = readiness.publish(bus, better, T0 + 1)
        assert [delivery.event.key for delivery in held] == ["n1"]
        assert placed == [f"ready:{SLUG}:urgent:0", f"ready:{SLUG}:n2:0"]
        assert drained(queue) == ["urgent", "n2"]


async def erased(self: Any, sequence: int) -> None:
    """The delete the hub asked for before: the client's own, which has the server erase the message."""
    await self._js.delete_msg(self._stream, sequence)


def rebuilt(folder: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[float, list[dict[str, Any]], list[str], bool]:
    """Puts an urgent task before LINE waiting ones on a server that stores on disk, in a storage block that offers since
    gone have filled: the seconds the hub needs, the deletes it asks for, the line it leaves and whether the server kept
    the file of that block instead of writing a new one."""
    normal = [task(f"n{number:02}") for number in range(LINE)]
    deletes: list[dict[str, Any]] = []
    with nats_server.running(folder / "nats", on_disk=True) as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url))
        try:
            hub = cast(Bus, bus)
            queue: Any = hub.queue(readiness.queue_name(SLUG, "eng"), QueuePolicy())
            readiness.publish(hub, snapshot(doc(normal[:1])), T0)
            for number in range(7):
                gone = readiness.offer(task(f"gone{number}"), snapshot(doc([])), T0)
                assert queue.offer(replace(gone, data={**gone.data, "pad": "x" * 900_000}))
            assert len(readiness.publish(hub, snapshot(doc(normal)), T0)) == LINE - 1
            files = [file for file in (folder / "nats").rglob("*.blk") if queue._stream in file.parts]
            block = max(files, key=lambda file: int(file.stem))
            held = folder / "held"
            held.hardlink_to(block)
            client: Any = cast(Any, bus)._nc
            request = client.request

            async def recorded(subject: str, payload: bytes = b"", *args: Any, **kwargs: Any) -> Any:
                if ".STREAM.MSG.DELETE." in subject:
                    deletes.append(json.loads(payload))
                return await request(subject, payload, *args, **kwargs)

            monkeypatch.setattr(client, "request", recorded)
            better = snapshot(doc([*normal, task("urgent", rank="urgent")]))
            began = time.monotonic()
            readiness.publish(hub, better, T0 + 1)
            seconds = time.monotonic() - began
            return seconds, deletes, drained(queue), held.samefile(block)
        finally:
            bus.close()


@pytest.mark.integration
@pytest.mark.feature("ready-line-rebuilt-unerased")
def test_a_line_of_88_offers_is_rebuilt_without_the_server_erasing_each_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    in_order = ["urgent", *(f"n{number:02}" for number in range(LINE))]
    (tmp_path / "after").mkdir()
    after, deletes, line, kept = rebuilt(tmp_path / "after", monkeypatch)
    assert line == in_order
    assert [asked.get("no_erase") for asked in deletes] == [True] * LINE, f"{LINE} offers rebuilt in {after:.3f} s"
    assert kept
    assert after < REBUILD_S
    monkeypatch.setattr(nats.NatsWorkQueue, "_delete", erased)
    (tmp_path / "before").mkdir()
    before, deletes, line, kept = rebuilt(tmp_path / "before", monkeypatch)
    assert line == in_order
    assert [asked.get("no_erase") for asked in deletes] == [None] * LINE
    assert not kept
    warnings.warn(f"{LINE} offers rebuilt in {before:.3f} s before and {after:.3f} s after", stacklevel=1)


def test_the_registered_check_fails_once_a_removed_offer_is_erased(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["offer-removed-unerased"] is offer_removed_unerased.marked
    assert offer_removed_unerased.marked()
    monkeypatch.setattr(nats.NatsWorkQueue, "_delete", erased)
    assert not offer_removed_unerased.marked()
