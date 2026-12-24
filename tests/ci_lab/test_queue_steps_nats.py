"""The lab queue changes its jobs the same on Redis, by its scripts, and on NATS records, by its steps."""

import os
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_lab import merged_retirement as retirement
from scripts.ci_lab import queue
from scripts.ci_lab.leases import Leases
from scripts.ci_lab.queue_steps import Change, on_records
from scripts.ci_lab.requirements import GIB
from scripts.ci_lab.units import Unit
from scripts.events.bus import StateConflict
from scripts.inbox.records import Records, Step
from tests.ci_lab.test_queue import found, unit
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened, shares

ROOT = Path(__file__).resolve().parents[2]
WITHOUT_NATS = """
import sys
sys.modules["nats"] = None
import fakeredis
from scripts.ci_lab.queue import Queue
from scripts.ci_lab.units import Unit
jobs = Queue(fakeredis.FakeRedis(decode_responses=True))
print(*jobs.enqueue([Unit("test", "a", ("tests/a.py::t",), "")], "head", {}), len(jobs.pending()))
print("scripts.inbox.record_client" in sys.modules)
"""
QUEUE_FILES = (
    "tests/ci_lab/test_queue.py",
    *shares("tests/ci_lab/test_leases.py", 5),
    "tests/ci_lab/test_queue_retention.py",
    *shares("tests/ci_lab/test_queue_retirement.py", 5),
    "tests/ci_lab/test_retirement_boundaries.py",
    *shares("tests/ci_lab/test_scheduler_obsolete_merged.py", 5),
)
DRAINS_THE_OLD_DONE_SET = (
    "tests/ci_lab/test_queue_retention.py::test_drain_removes_each_named_job_and_gives_only_done_or_lost_records_the_retention",
    "tests/ci_lab/test_queue_retention.py::test_each_pass_drains_at_most_one_batch_of_the_old_done_set_then_stops_reading_it",
)
COUNTS_THE_READS_ON_REDIS = tuple(
    f"tests/ci_lab/test_leases.py::{name}"
    for name in (
        "test_a_lease_of_units_that_share_a_worker_reads_no_lease_record",
        "test_a_lease_poll_reads_one_page_of_a_long_pending_order",
        "test_a_lease_reads_no_page_once_its_slots_are_full",
        "test_expiry_between_candidate_operations_preserves_an_earlier_grant",
        "test_lease_stops_reading_once_slots_run_out",
        "test_one_take_grants_a_worker_one_type_gate_unit_and_reads_its_leases_once",
    )
)


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("lab") / "nats") as found:
        yield found


@pytest.fixture(params=["redis", "records"])
def client(request: pytest.FixtureRequest) -> Iterator[Any]:
    import fakeredis

    if request.param == "redis":
        yield fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
        return
    with opened(request.getfixturevalue("url"), f"lab-{abs(hash(request.node.name))}") as records:
        yield records


@pytest.mark.feature("lab-queue-on-records")
def test_a_large_grade_is_enqueued_in_order_and_again_once_its_jobs_crashed(client: Any) -> None:
    jobs = queue.Queue(client)
    units = [unit(f"u{number:04}") for number in range(1_000)]
    names = [f"head:test:{one.key}" for one in units]

    assert jobs.enqueue(units, "head", {}) == names
    assert jobs.pending() == names
    assert jobs.enqueue(units, "head", {}) == []

    pipe = client.pipeline(transaction=False)
    for name in names:
        pipe.hset(f"{queue.PREFIX}job:{name}", mapping={"state": "done", "outcome": "crash"})
    pipe.delete(f"{queue.PREFIX}pending", f"{queue.PREFIX}head:head:pending")
    pipe.sadd(f"{queue.PREFIX}head:head:done", *names)
    pipe.execute()
    assert jobs.enqueue(units, "head", {}) == names
    assert jobs.pending() == names
    assert jobs.members("head", "pending") == set(names)
    assert jobs.members("head", "done") == set()


@pytest.mark.feature("lab-queue-on-records")
def test_one_job_goes_through_every_change_of_the_queue(client: Any) -> None:
    jobs, a, b = queue.Queue(client), "head:test:a", "head:test:b"
    room = 4 * GIB
    assert jobs.enqueue([unit("a"), unit("b")], "head", {}) == [a, b]
    assert jobs.enqueue([unit("b")], "head", {}, rank=2) == []
    assert jobs.pending() == [b, a]
    assert jobs.enqueue([unit("m", kind="mutant")], "pull", {}) == ["pull:mutant:m"]
    assert jobs.enqueue([unit("m", kind="mutant")], "pull", {}, rank=1) == []
    assert client.hget(f"{queue.PREFIX}job:pull:mutant:m", "lag") == str(queue.LAG)
    assert jobs.drop("pull") == ["pull:mutant:m"]
    assert [jobs.demote("head"), jobs.demote("head")] == [[b], []]

    assert not jobs.claim(found(jobs, a), "w", "tok", 100, 50, 1)
    assert jobs.claim(found(jobs, a), "w", "tok", 100, 50, room)
    assert not jobs.claim(found(jobs, a), "w", "other", 100, 50, room)
    assert not jobs.claim(found(jobs, b), "w", "other", 100, 50, found(jobs, a).requirement.memory_bytes)
    assert not jobs.extend(a, "wrong", 200)
    assert jobs.extend(a, "tok", 200, 60)
    assert jobs.reap(found(jobs, a), 199, 1) == ""
    assert jobs.reap(found(jobs, a), 200, 1) == "pending"
    assert jobs.claim(found(jobs, a), "w", "tok", 300, 250, room)
    assert not jobs.finish(found(jobs, a), "wrong", "passed")
    assert jobs.finish(found(jobs, a), "tok", "passed")
    assert [jobs.tally(found(jobs, a)), jobs.tally(found(jobs, a))] == [True, False]
    assert [jobs.retry(found(jobs, a)), jobs.retry(found(jobs, a))] == [True, False]
    assert jobs.claim(found(jobs, a), "w", "tok", 400, 350, room)
    assert jobs.reap(found(jobs, a), 400, 1) == "lost"
    ended = found(jobs, a)
    assert (ended.state, ended.outcome, ended.attempts) == ("lost", "lost", 2)
    assert ended.lease_history == (
        {"leased_ms": 50, "heartbeat_ms": 60, "expires_ms": 200, "reaped_ms": 200, "worker": "w"},
        {"leased_ms": 250, "heartbeat_ms": 0, "expires_ms": 300, "outcome": "passed", "worker": "w"},
        {"leased_ms": 350, "heartbeat_ms": 0, "expires_ms": 400, "reaped_ms": 400, "worker": "w"},
    )
    assert jobs.members("head", "done") == {a}
    assert jobs.leased() == []
    assert client.pttl(f"{queue.PREFIX}job:{a}") > 0

    assert jobs.retire([a, b, "head:test:gone"]) == [b]
    assert not jobs.tally(replace(ended, id="head:test:gone"))
    assert jobs.pending() == []
    assert jobs.job(b) is None
    jobs.offer("w", 1, 10)
    jobs.offer("v", 1, 20)
    assert [jobs.prune(20), jobs.prune(20)] == [1, 0]


@pytest.mark.feature("lab-queue-on-records")
def test_a_proof_is_registered_once_and_only_its_own_lane_is_cleared(client: Any) -> None:
    keys = ["replacements", "index", "sequence", "registered"]
    register = Change(client, retirement.REGISTER, retirement._register)  # pyright: ignore[reportPrivateUsage]
    unlane = Change(client, retirement.UNLANE, retirement._unlane)  # pyright: ignore[reportPrivateUsage]
    assert [register(keys, [f"r|{head}", "proof", "r", head]) for head in ("one", "two", "one")] == [1, 1, 0]
    assert client.zrange("index", 0, -1) == ["r|two", "r|one"]
    assert client.hgetall("registered") == {"r": "one"}
    client.set("lane", "run")
    assert [unlane(["lane"], [run]) for run in ("other", "run")] == [0, 1]
    assert client.get("lane") is None


@pytest.mark.feature("lab-queue-on-records")
def test_workers_that_poll_at_once_each_get_a_job_of_their_own(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    refused: list[Step] = []
    commit = Records.commit

    def counted(self: Records, step: Step) -> None:
        try:
            commit(self, step)
        except StateConflict:
            refused.append(step)
            raise

    monkeypatch.setattr(Records, "commit", counted)
    jobs = queue.Queue(client)
    names = jobs.enqueue([unit(f"u{number:03}") for number in range(450)], "head", {})
    lab = Leases(jobs, 60_000, lambda: 1_000, lambda _: None, 50)
    with ThreadPoolExecutor(8) as pool:
        polls = [pool.submit(lab.lease, f"w{number % 8}", 1, frozenset(), 0) for number in range(24)]
        grants = [grant for poll in polls for grant in poll.result()]
    assert sorted(grant.job for grant in grants) == names[:24]
    assert jobs.pending() == names[24:]
    assert refused == []


@pytest.mark.feature("lab-queue-on-records")
def test_a_poll_on_records_leaves_out_what_was_claimed_since_and_the_next_one_reads_it_again(client: Any) -> None:
    jobs = queue.Queue(client)
    a, b = jobs.enqueue([unit("a"), unit("b")], "head", {})
    offered = jobs.waiting()
    assert next(offered)[0] == a
    assert jobs.claim(found(jobs, b), "w", "tok", 100, 50)
    assert [name for name, _ in offered] == ([] if on_records(client) else [b])
    assert jobs.reap(found(jobs, b), 100, 1) == "pending"
    assert [(name, read()) for name, read in jobs.waiting()] == [(name, found(jobs, name)) for name in (b, a)]


@pytest.mark.feature("lab-reaped-unit-leases-next")
def test_a_reaped_job_is_placed_a_quarter_band_ahead_and_a_retried_one_at_its_new_sequence_number(client: Any) -> None:
    jobs = queue.Queue(client)
    a, b, m = jobs.enqueue([unit("a"), unit("b"), unit("m", kind="mutant")], "pull", {}, rank=1)
    for name in (a, b, m):
        assert jobs.claim(found(jobs, name), "w", "tok", 100, 50)
    assert jobs.finish(found(jobs, b), "tok", "crash")

    assert [jobs.reap(found(jobs, name), 100, 1) for name in (a, m)] == ["pending", "pending"]
    assert jobs.retry(found(jobs, b))

    base = (1 - queue.RANKS) * queue.BAND
    placed = {name: client.zscore(f"{queue.PREFIX}pending", name) for name in (a, m, b)}
    assert placed == {a: base + 4 - queue.FRONT, m: base + 5 + queue.LAG - queue.FRONT, b: base + 6}
    assert jobs.pending() == [a, b, m]


@pytest.mark.feature("lab-queue-on-records")
def test_a_poll_that_runs_out_of_time_keeps_what_it_was_granted(client: Any) -> None:
    jobs, now = queue.Queue(client), [1_000]
    names = jobs.enqueue([unit(f"u{number}") for number in range(3)], "head", {})

    def loading(_: Unit) -> str:
        now[0] += 10
        return ""

    lab = Leases(jobs, 60_000, lambda: now[0], lambda _: None, 50, manifests=loading)
    assert [grant.job for grant in lab.lease("w", 3, frozenset(), 15)] == names[:1]
    assert jobs.pending() == names[1:]


@pytest.mark.feature("lab-queue-on-records")
def test_only_one_of_finishing_and_reaping_a_job_at_once_wins(client: Any) -> None:
    """Two queues, so the records and not the turn of one queue decide."""
    finisher, reaper = queue.Queue(client), queue.Queue(client)
    names = finisher.enqueue([unit(f"u{number}") for number in range(20)], "head", {})
    ended: set[str] = set()
    with ThreadPoolExecutor(2) as pool:
        for name in names:
            job = found(finisher, name)
            assert finisher.claim(job, "w", "tok", 100, 50)
            finishing = pool.submit(finisher.finish, job, "tok", "passed")
            reaping = pool.submit(reaper.reap, job, 100, 1)
            won = (finishing.result(), reaping.result())
            assert won in ((True, ""), (False, "pending"))
            assert found(finisher, name).state == ("done" if won[0] else "pending")
            ended |= {name} if won[0] else set()
    assert finisher.leased() == []
    assert finisher.members("head", "done") == ended
    assert finisher.members("head", "pending") == set(finisher.pending()) == set(names) - ended


@pytest.mark.feature("lab-tally-outside-writer-turn")
def test_a_finished_job_is_counted_once_while_other_writers_hold_the_turn(client: Any) -> None:
    """Two queues, so the records and not the turn of one queue decide who counts."""
    first, second = queue.Queue(client), queue.Queue(client)
    [name] = first.enqueue([unit("a")], "head", {})
    assert first.claim(found(first, name), "w", "tok", 100, 50)
    assert first.finish(found(first, name), "tok", "passed")
    job = found(first, name)
    with ThreadPoolExecutor(2) as pool, first.turn, second.turn:
        counts = [pool.submit(jobs.tally, job) for jobs in (first, second)]
        assert sorted(count.result(timeout=20) for count in counts) == [False, True]


@pytest.mark.feature("lab-queue-on-records")
def test_the_queue_works_on_plain_redis_where_nats_is_not_installed() -> None:
    environ = {name: value for name, value in os.environ.items() if name != "AGENTIHOOKS_SWARM_STORE"}
    found = subprocess.run(
        [sys.executable, "-c", WITHOUT_NATS], cwd=ROOT, env=environ, capture_output=True, text=True, check=True
    )
    assert found.stdout.split() == ["head:test:a", "1", "False"]


@pytest.mark.feature("lab-queue-on-records")
@pytest.mark.parametrize("name", QUEUE_FILES)
def test_the_queue_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored", (*DRAINS_THE_OLD_DONE_SET, *COUNTS_THE_READS_ON_REDIS))
