"""A load build of the lab scheduler reads what changed in the waiting queue since the last one, and gives the figures a
read of every record gives."""

import json
import multiprocessing
import os
import random
import resource
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import asdict, replace
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_lab import queue, scheduler
from scripts.ci_lab.capacity import Load
from scripts.ci_lab.units import Priority
from scripts.inbox.records import Record
from tests.ci_lab.test_queue import found, unit
from tests.ci_lab.test_queue_reads_nats import _cut as cut
from tests.ci_lab.test_queue_reads_nats import _received as received
from tests.ci_lab.test_queue_reads_nats import client as client
from tests.ci_lab.test_queue_reads_nats import url as url
from tests.events.nats_server import running
from tests.inbox.records_backend import opened

WAITING = 600
NOW = 1000
QUIET = 20


@pytest.fixture
def line_url(tmp_path: Path) -> Iterator[str]:
    with running(tmp_path / "line-records", on_disk=True) as address:
        yield address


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


def _full_pending_slots(jobs: queue.Queue) -> dict[str, int]:
    return {name: job.requirement.slots for name, job in jobs._keep(*jobs._order()).items()}


def _cold_replay(url: str, bucket: str, sender: Connection, members: int, before: bool) -> None:
    with opened(url, bucket) as client:
        records = client.store.records
        at_once, many, below = records.at_once, records.many, records.below
        counts: Counter[str] = Counter()

        def heads(keys: list[str]) -> tuple[dict[str, Record], bool]:
            found, together = at_once(keys)
            counts["heads"] += len(found)
            return found, together

        def named(keys: list[str]) -> dict[str, Record]:
            found = many(keys)
            counts["named"] += len(found)
            return found

        def parts(root: str, beside: str = "", revision: int = 0) -> dict[str, Record]:
            found = below(root, beside, revision)
            counts["parts"] += len(found)
            return found

        engine = _lab(client)
        builds = []
        with (
            patch.object(records, "at_once", heads),
            patch.object(records, "many", named),
            patch.object(records, "below", parts),
            patch.object(queue.Queue, "pending_slots", _full_pending_slots if before else queue.Queue.pending_slots),
        ):
            for _ in range(3):
                counts.clear()
                began = time.process_time()
                load = engine.load(NOW)
                cpu = time.process_time() - began
                builds.append({"cpu": cpu, "reads": dict(counts), "load": asdict(load)})
        peak_mib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        job = next(engine.queue.waiting())[1]()
        assert job is not None and len(job.unit.members) == members
        sender.send({"pid": os.getpid(), "builds": builds, "peak_mib": peak_mib})
    sender.close()


def _replayed(url: str, bucket: str, members: int = 1000, before: bool = False) -> dict[str, Any]:
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_cold_replay, args=(url, bucket, sender, members, before))
    process.start()
    sender.close()
    try:
        assert receiver.poll(180), f"cold load process ended {process.exitcode} without a result"
        result = receiver.recv()
        process.join(20)
        assert process.exitcode == 0
        return result
    finally:
        receiver.close()
        if process.is_alive():
            process.terminate()
            process.join(20)


@pytest.mark.feature("lab-load-reads-changes")
def test_a_cold_load_reads_slots_without_the_waiting_records_payloads(
    url: str, request: pytest.FixtureRequest, tmp_path: Path
) -> None:
    bucket = f"cold-load-{abs(hash(request.node.name))}"
    members = tuple(f"tests/part_{number:04}.py::test_{'case_' * 10}{number:04}" for number in range(1000))
    units = [replace(unit(f"u{number:04}"), members=members) for number in range(WAITING)]
    needs = {item.key: queue.Requirement(slots=1 + number % 3) for number, item in enumerate(units)}
    with opened(url, bucket) as client:
        names = queue.Queue(client).enqueue(units, "head", needs)
        for grade in range(120):
            _grade(client, f"grade-{grade}", Priority.PROMOTION, names[grade::120])
    results = [_replayed(url, bucket) for _ in range(3)]
    evidence = Path(os.environ.get("RUNNER_TEMP", str(tmp_path))) / "proof-reports" / f"cold-load-{os.getpid()}.txt"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(json.dumps({"waiting": WAITING, "grades": 120, "results": results}))
    expected = [scheduler.UNIT_ESTIMATE_S * (1 + number % 3) for number in range(WAITING)]
    for result in results:
        cold, *warm = result["builds"]
        assert cold["load"]["pending_slots"] == {"promotion": sum(1 + number % 3 for number in range(WAITING))}
        assert cold["load"]["pending"] == {"promotion": expected}
        assert all(build["load"] == cold["load"] for build in warm)
        assert sum(cold["reads"].values()) <= 5 * WAITING, result
        assert sum(warm[-1]["reads"].values()) <= QUIET, result


@pytest.mark.feature("lab-load-reads-changes")
@pytest.mark.parametrize("waiting", [600, 29000])
def test_the_live_sized_waiting_line_replay_preserves_demand_and_bounds_memory(
    line_url: str, request: pytest.FixtureRequest, tmp_path: Path, waiting: int
) -> None:
    url = line_url
    bucket = f"live-sized-load-{abs(hash(request.node.name))}"
    promotion = round(waiting * 619 / 29000)
    units = [unit(f"u{number:05}") for number in range(waiting)]
    needs = {item.key: queue.Requirement(slots=1 + number % 3) for number, item in enumerate(units)}
    with opened(url, bucket) as client:
        names = queue.Queue(client).enqueue(units, "head", needs)
        _grade(client, "promotion", Priority.PROMOTION, names[:promotion])
        for grade in range(119):
            _grade(client, f"backfill-{grade}", Priority.BACKFILL, names[promotion:][grade::119])
    before = _replayed(url, bucket, members=2, before=True)
    after = _replayed(url, bucket, members=2)
    evidence = Path(os.environ.get("RUNNER_TEMP", str(tmp_path))) / "proof-reports" / f"line-load-{waiting}.txt"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.write_text(
        json.dumps(
            {
                "waiting": waiting,
                "grades": 120,
                "promotion": promotion,
                "backfill": waiting - promotion,
                "shape": "test_queue.unit: two test members, default inline job record",
                "before": before,
                "after": after,
            }
        )
    )
    expected = {
        "promotion": [scheduler.UNIT_ESTIMATE_S * (1 + number % 3) for number in range(promotion)],
        "backfill": [scheduler.UNIT_ESTIMATE_S * (1 + number % 3) for number in range(promotion, waiting)],
    }
    reference = before["builds"][0]["load"]
    assert reference["pending"] == expected
    for result in (before, after):
        assert result["peak_mib"] < 1536, result["peak_mib"]
        assert all(build["load"] == reference for build in result["builds"])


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
