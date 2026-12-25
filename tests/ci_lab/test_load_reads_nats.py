"""A load build of the lab scheduler reads what changed in the waiting queue since the last one, and gives the figures a
read of every record gives."""

import json
import random
from collections.abc import Sequence
from typing import Any

import pytest

from scripts.ci_lab import queue, scheduler
from scripts.ci_lab.capacity import Load
from scripts.ci_lab.units import Priority
from tests.ci_lab.test_queue import found, unit
from tests.ci_lab.test_queue_reads_nats import _cut as cut
from tests.ci_lab.test_queue_reads_nats import _received as received
from tests.ci_lab.test_queue_reads_nats import client as client
from tests.ci_lab.test_queue_reads_nats import url as url

WAITING = 600
NOW = 1000
QUIET = 20


def _lab(client: Any) -> scheduler.Scheduler:
    """A scheduler over client for load builds, which read no object store, port or setting."""
    return scheduler.Scheduler(client, None, None, None)  # pyright: ignore[reportArgumentType]


def _grade(client: Any, run: str, tier: Priority, jobs: Sequence[str]) -> None:
    """Store a live grade that holds the jobs."""
    record = {"revision": 1, "tier": int(tier), "hits": 0, "jobs": list(jobs)}
    client.hset(scheduler.RECORDS, run, json.dumps(record))
    client.hset(scheduler.REVISIONS, run, 1)
    client.sadd(scheduler.LIVE, run)


def _waiting(client: Any) -> list[str]:
    """Enqueue WAITING units of one to three slots in a live grade and return their jobs."""
    units = [unit(f"u{number:04}") for number in range(WAITING)]
    needs = {item.key: queue.Requirement(slots=1 + number % 3) for number, item in enumerate(units)}
    names = queue.Queue(client).enqueue(units, "head", needs)
    _grade(client, "grade-head", Priority.PROMOTION, names)
    return names


def _built(engine: scheduler.Scheduler) -> tuple[Load, int]:
    before = received(engine.client)
    load = engine.load(NOW)
    return load, received(engine.client) - before


@pytest.mark.feature("lab-load-reads-changes")
def test_a_second_load_build_with_nothing_changed_reads_no_waiting_unit(client: Any) -> None:
    names = _waiting(client)
    engine = _lab(client)
    first, whole = _built(engine)
    again, quiet = _built(engine)
    assert first.pending_slots == {"promotion": 2 * WAITING}
    assert len(first.pending["promotion"]) == len(names)
    assert whole > WAITING
    assert again == first
    assert quiet <= QUIET


@pytest.mark.feature("lab-load-reads-changes")
def test_a_load_build_after_one_claim_and_one_new_unit_reads_a_few_records(client: Any) -> None:
    names = _waiting(client)
    _grade(client, "grade-late", Priority.QUEUE, ["late:test:new"])
    engine, writer = _lab(client), queue.Queue(client)
    engine.load(NOW)
    assert writer.claim(found(writer, names[0]), "w", "tok", 100, 50)
    assert writer.enqueue([unit("new")], "late", {}) == ["late:test:new"]
    load, changed = _built(engine)
    assert load.pending_slots == {"promotion": 2 * WAITING - 1, "queue": 1}
    assert load.running_slots == {"promotion": 1}
    assert changed <= 3 * QUIET


@pytest.mark.feature("lab-load-reads-changes")
def test_the_waiting_figures_equal_a_read_of_every_record_after_every_change(client: Any) -> None:
    names = _waiting(client)
    late = [f"late:test:new-{turn}" for turn in range(30)]
    _grade(client, "grade-late", Priority.QUEUE, late)
    engine, writer = _lab(client), queue.Queue(client)
    classes = dict.fromkeys(names, "promotion") | dict.fromkeys(late, "queue")
    chance = random.Random(16598)
    engine.load(NOW)
    for turn in range(30):
        name = chance.choice(writer.pending())
        match turn % 6:
            case 0:
                assert writer.claim(found(writer, name), "w", "tok", 100, 50)
            case 1:
                assert writer.claim(found(writer, name), "w", "tok", 100, 50)
                assert writer.reap(found(writer, name), 100, 1) == "pending"
            case 2:
                assert writer.retire([name]) == [name]
            case 3:
                need = {f"new-{turn}": queue.Requirement(slots=4)}
                writer.enqueue([unit(f"new-{turn}")], "late", need, rank=chance.randrange(queue.RANKS))
            case 4:
                writer.enqueue([found(writer, name).unit], name.partition(":")[0], {}, rank=0)
            case _:
                assert engine.queue.claim(found(writer, name), "w", "tok", 100, 50)
                assert engine.queue.finish(found(writer, name), "tok", "passed")
                assert engine.queue.retry(found(writer, name))
        pending: dict[str, list[float]] = {}
        for job, (slots, _) in writer.slots(writer.pending()).items():
            pending.setdefault(classes[job], []).append(scheduler.UNIT_ESTIMATE_S * slots)
        load = engine.load(NOW)
        assert load.pending == pending
        assert load.pending_slots == {
            name: sum(estimates) / scheduler.UNIT_ESTIMATE_S for name, estimates in pending.items()
        }


@pytest.mark.feature("lab-load-reads-changes")
def test_a_waiting_unit_whose_record_is_gone_counts_nowhere(client: Any) -> None:
    names = _waiting(client)
    client.delete(f"{queue.PREFIX}job:{names[0]}")
    engine = _lab(client)
    assert engine.load(NOW).pending_slots == {"promotion": 2 * WAITING - 1}
    assert engine.load(NOW).pending_slots == {"promotion": 2 * WAITING - 1}


@pytest.mark.feature("lab-load-reads-changes")
def test_a_load_build_reads_every_waiting_unit_again_after_a_restart_and_a_lost_connection(client: Any) -> None:
    _waiting(client)
    engine = _lab(client)
    first, _ = _built(engine)
    cut(client.store.records.bus)
    after, whole = _built(engine)
    assert after == first
    assert whole > WAITING
    restarted, whole = _built(_lab(client))
    assert restarted == first
    assert whole > WAITING
