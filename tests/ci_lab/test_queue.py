from collections.abc import Iterator, Sequence
from typing import Any

import pytest

from scripts.ci_lab import queue
from scripts.ci_lab.units import Unit


@pytest.fixture
def client() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture
def jobs(client) -> queue.Queue:
    return queue.Queue(client)


def found(jobs: queue.Queue, job: str) -> queue.Job:
    record = jobs.job(job)
    assert record is not None
    return record


def unit(key: str, kind: str = "test") -> Unit:
    return Unit(kind=kind, key=key, members=(f"tests/{key}.py::a", f"tests/{key}.py::b"))


def test_enqueue_records_pending_jobs_in_order_per_head(jobs: queue.Queue) -> None:
    needs = {"b": queue.Requirement(slots=3, capabilities=frozenset({"net", "browser"}), memory_bytes=1024**3)}

    ids = jobs.enqueue([unit("a"), unit("b"), unit("c", kind="mutant")], "h1", needs)

    assert ids == ["h1:test:a", "h1:test:b", "h1:mutant:c"]
    assert jobs.pending() == ids
    assert jobs.members("h1", "pending") == set(ids)
    assert jobs.members("h1", "leased") == set()
    assert jobs.members("h1", "done") == set()
    job = found(jobs, "h1:test:b")
    assert job == queue.Job(
        id="h1:test:b",
        head="h1",
        enqueued_ms=job.enqueued_ms,
        unit=unit("b"),
        requirement=queue.Requirement(slots=3, capabilities=frozenset({"net", "browser"}), memory_bytes=1024**3),
        state="pending",
        attempts=0,
        worker="",
        outcome="",
    )
    assert found(jobs, "h1:test:a").requirement == queue.Requirement(
        slots=1, capabilities=frozenset(), memory_bytes=1024**3
    )


@pytest.mark.feature("lab-worker-executors")
def test_enqueue_stores_the_base_and_grader_revision_each_job_reads(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "h1", {}, "b1", "g1")
    jobs.enqueue([unit("c")], "h2", {})

    assert (found(jobs, "h1:test:a").base, found(jobs, "h1:test:a").grader) == ("b1", "g1")
    assert (found(jobs, "h2:test:c").base, found(jobs, "h2:test:c").grader) == ("", "")


def take(
    jobs: queue.Queue, job: str, worker: str = "w1", token: str = "tok", expires_ms: int = 100, leased_ms: int = 0
) -> bool:
    return jobs.claim(found(jobs, job), worker, token, expires_ms, leased_ms)


def test_enqueue_skips_jobs_already_known(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    assert take(jobs, "h1:test:a")

    assert jobs.enqueue([unit("a"), unit("b")], "h1", {}) == ["h1:test:b"]
    assert jobs.pending() == ["h1:test:b"]
    assert found(jobs, "h1:test:a").state == "leased"


@pytest.mark.feature("lab-lost-unit-leaves-gate-neutral")
def test_enqueue_starts_a_lost_job_again_as_a_fresh_pending_job(jobs: queue.Queue, client: Any) -> None:
    record = f"{queue.PREFIX}job:h1:test:a"
    jobs.enqueue([unit("a")], "h1", {})
    assert take(jobs, "h1:test:a", expires_ms=100)
    assert jobs.reap(found(jobs, "h1:test:a"), 100, 0) == "lost"
    assert jobs.tally(found(jobs, "h1:test:a")) is True
    assert client.pttl(record) > 0

    assert jobs.enqueue([unit("a")], "h1", {}, base="b2", grader="g2", rank=1) == ["h1:test:a"]

    job = found(jobs, "h1:test:a")
    assert (job.state, job.attempts, job.outcome, job.worker) == ("pending", 0, "", "")
    assert (job.base, job.grader, job.rank) == ("b2", "g2", 1)
    assert jobs.pending() == ["h1:test:a"]
    assert jobs.members("h1", "pending") == {"h1:test:a"}
    assert jobs.members("h1", "done") == set()
    assert client.pttl(record) == -1
    assert jobs.tally(job) is True


@pytest.mark.feature("lab-lost-unit-leaves-gate-neutral")
@pytest.mark.parametrize("outcome", ["crash", "cannot_run"])
def test_enqueue_starts_a_job_its_worker_ended_without_a_verdict_again(
    jobs: queue.Queue, client: Any, outcome: str
) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    assert take(jobs, "h1:test:a")
    assert jobs.finish(found(jobs, "h1:test:a"), "tok", outcome)

    assert jobs.enqueue([unit("a")], "h1", {}) == ["h1:test:a"]

    job = found(jobs, "h1:test:a")
    assert (job.state, job.attempts, job.outcome) == ("pending", 0, "")
    assert jobs.pending() == ["h1:test:a"]
    assert jobs.members("h1", "done") == set()
    assert client.pttl(f"{queue.PREFIX}job:h1:test:a") == -1


@pytest.mark.parametrize("outcome", ["passed", "failed", "gate_failed", "survived"])
def test_enqueue_leaves_a_job_that_ended_with_a_verdict_as_it_is(jobs: queue.Queue, outcome: str) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    assert take(jobs, "h1:test:a")
    assert jobs.finish(found(jobs, "h1:test:a"), "tok", outcome)
    before = found(jobs, "h1:test:a")

    assert jobs.enqueue([unit("a")], "h1", {}, rank=0) == []

    assert found(jobs, "h1:test:a") == before
    assert jobs.pending() == []
    assert jobs.members("h1", "done") == {"h1:test:a"}


def test_same_unit_on_two_heads_is_two_jobs(jobs: queue.Queue) -> None:
    assert jobs.enqueue([unit("a")], "h1", {}) == ["h1:test:a"]
    assert jobs.enqueue([unit("a")], "h2", {}) == ["h2:test:a"]
    assert jobs.pending() == ["h1:test:a", "h2:test:a"]
    assert jobs.members("h2", "pending") == {"h2:test:a"}


def test_supersede_drops_pending_and_keeps_leased(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b"), unit("c")], "old", {})
    jobs.enqueue([unit("a")], "new", {})
    assert take(jobs, "old:test:b")

    assert jobs.supersede("old") == ["old:test:a", "old:test:c"]

    assert jobs.pending() == ["new:test:a"]
    assert jobs.job("old:test:a") is None
    assert jobs.job("old:test:c") is None
    assert found(jobs, "old:test:b").state == "leased"
    assert jobs.members("old", "pending") == set()
    assert jobs.members("old", "leased") == {"old:test:b"}
    assert jobs.members("new", "pending") == {"new:test:a"}
    assert jobs.supersede("old") == []


@pytest.mark.feature("lab-retire-gone-merge-groups")
def test_drop_removes_the_pending_jobs_of_a_head_and_keeps_its_leased_ones(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b"), unit("c")], "old", {})
    jobs.enqueue([unit("a")], "new", {})
    assert take(jobs, "old:test:b")

    assert jobs.drop("old") == ["old:test:a", "old:test:c"]

    assert jobs.pending() == ["new:test:a"]
    assert jobs.job("old:test:a") is None
    assert jobs.job("old:test:c") is None
    assert found(jobs, "old:test:b").state == "leased"
    assert jobs.members("old", "pending") == set()
    assert jobs.members("old", "leased") == {"old:test:b"}
    assert jobs.members("new", "pending") == {"new:test:a"}
    assert jobs.drop("old") == []


def test_claim_is_won_once(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    record = found(jobs, "h1:test:a")

    assert jobs.claim(record, "w1", "t1", 100, 0) is True
    assert jobs.claim(record, "w2", "t2", 100, 0) is False
    assert jobs.pending() == []
    assert (found(jobs, "h1:test:a").worker, jobs.token("h1:test:a")) == ("w1", "t1")


def test_claim_records_the_lease(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b")], "h1", {})
    assert take(jobs, "h1:test:a", "w1", "tok", 100)

    leased = found(jobs, "h1:test:a")
    assert (leased.state, leased.worker) == ("leased", "w1")
    assert jobs.token("h1:test:a") == "tok"
    assert jobs.members("h1", "leased") == {"h1:test:a"}
    assert jobs.members("h1", "pending") == {"h1:test:b"}
    assert jobs.expired(99) == []
    assert jobs.expired(100) == ["h1:test:a"]


@pytest.mark.feature("lab-scheduler-metrics")
def test_claim_records_when_the_lease_started_and_an_older_lease_reads_zero(jobs: queue.Queue, client) -> None:
    jobs.enqueue([unit("a"), unit("b")], "h1", {})
    assert found(jobs, "h1:test:a").leased_ms == 0
    assert take(jobs, "h1:test:a", expires_ms=1100, leased_ms=1000)
    assert found(jobs, "h1:test:a").leased_ms == 1000
    assert take(jobs, "h1:test:b", expires_ms=1100, leased_ms=1000)
    client.hdel("agentihooks-ci:queue:job:h1:test:b", "leased_ms")
    assert found(jobs, "h1:test:b").leased_ms == 0


@pytest.mark.feature("lab-grades-the-pull-request-merge")
def test_a_job_enqueued_with_a_graded_commit_decodes_it_and_a_record_written_before_it_existed_decodes_none(
    jobs: queue.Queue, client
) -> None:
    jobs.enqueue([unit("a"), unit("b")], "h1", {}, "b1", "g1", graded_commit="m" * 40)
    assert found(jobs, "h1:test:a").graded_commit == "m" * 40
    client.hdel("agentihooks-ci:queue:job:h1:test:b", "graded_commit")
    assert found(jobs, "h1:test:b").graded_commit == ""


@pytest.mark.feature("lab-scheduler-metrics")
def test_tally_counts_each_finished_attempt_of_a_job_once(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b")], "h1", {})
    assert take(jobs, "h1:test:a")
    assert jobs.finish(found(jobs, "h1:test:a"), "tok", "crash")
    first = found(jobs, "h1:test:a")
    assert jobs.tally(first) is True
    assert jobs.tally(first) is False
    assert jobs.retry(first)
    assert take(jobs, "h1:test:a", "w2", "t2")
    assert jobs.finish(found(jobs, "h1:test:a"), "t2", "passed")
    second = found(jobs, "h1:test:a")
    assert second.attempts == 1
    assert jobs.tally(second) is True
    assert jobs.tally(second) is False
    assert jobs.tally(first) is False
    assert take(jobs, "h1:test:b")
    assert jobs.finish(found(jobs, "h1:test:b"), "tok", "passed")
    assert jobs.tally(found(jobs, "h1:test:b")) is True


def test_expired_includes_a_lease_at_time_zero(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    assert take(jobs, "h1:test:a", expires_ms=0)

    assert jobs.expired(0) == ["h1:test:a"]


def test_extend_needs_the_token_and_a_live_lease(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    assert jobs.extend("h1:test:a", "", 200) is False
    assert take(jobs, "h1:test:a")

    assert jobs.extend("h1:test:a", "wrong", 200) is False
    assert jobs.extend("h1:test:a", "", 200) is False
    assert jobs.expired(150) == ["h1:test:a"]
    assert jobs.extend("h1:test:a", "tok", 200) is True
    assert jobs.expired(150) == []
    assert jobs.expired(200) == ["h1:test:a"]


def test_finish_needs_the_token_once(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    assert take(jobs, "h1:test:a")
    record = found(jobs, "h1:test:a")

    assert jobs.finish(record, "wrong", "passed") is False
    assert jobs.finish(record, "", "passed") is False
    assert jobs.finish(record, "tok", "failed") is True
    assert jobs.finish(record, "tok", "passed") is False

    done = found(jobs, "h1:test:a")
    assert (done.state, done.outcome, done.worker) == ("done", "failed", "w1")
    assert jobs.token("h1:test:a") == ""
    assert jobs.members("h1", "done") == {"h1:test:a"}
    assert jobs.members("h1", "leased") == set()
    assert jobs.expired(10**9) == []


def test_reap_requeues_while_attempts_remain_then_marks_lost(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b")], "h1", {})
    assert take(jobs, "h1:test:a")
    record = found(jobs, "h1:test:a")

    assert jobs.reap(record, 99, 1) == ""
    assert jobs.reap(record, 100, 1) == "pending"
    assert jobs.reap(record, 100, 1) == ""

    again = found(jobs, "h1:test:a")
    assert (again.state, again.attempts, again.worker) == ("pending", 1, "")
    assert jobs.token("h1:test:a") == ""
    assert jobs.pending() == ["h1:test:a", "h1:test:b"]
    assert jobs.members("h1", "pending") == {"h1:test:a", "h1:test:b"}
    assert jobs.members("h1", "leased") == set()

    assert take(jobs, "h1:test:a", "w2", "t2", 300)
    assert jobs.reap(record, 300, 1) == "lost"

    lost = found(jobs, "h1:test:a")
    assert (lost.state, lost.outcome, lost.attempts) == ("lost", "lost", 1)
    assert jobs.token("h1:test:a") == ""
    assert jobs.members("h1", "done") == {"h1:test:a"}
    assert jobs.members("h1", "leased") == set()
    assert jobs.pending() == ["h1:test:b"]


def test_reap_allows_more_attempts(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "h1", {})
    record = found(jobs, "h1:test:a")
    assert take(jobs, "h1:test:a")
    assert jobs.reap(record, 100, 2) == "pending"
    assert take(jobs, "h1:test:a")
    assert jobs.reap(record, 100, 2) == "pending"
    assert found(jobs, "h1:test:a").attempts == 2
    assert take(jobs, "h1:test:a")
    assert jobs.reap(record, 100, 2) == "lost"


@pytest.mark.feature("lab-scheduler-test-units")
def test_retry_moves_a_finished_job_back_to_pending_with_one_more_attempt(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b")], "h1", {})
    assert take(jobs, "h1:test:a")
    record = found(jobs, "h1:test:a")
    assert jobs.retry(record) is False
    assert jobs.finish(record, "tok", "crash")

    assert jobs.retry(record) is True
    again = found(jobs, "h1:test:a")
    assert (again.state, again.outcome, again.attempts, again.worker) == ("pending", "", 1, "")
    assert jobs.token("h1:test:a") == ""
    assert jobs.pending() == ["h1:test:b", "h1:test:a"]
    assert jobs.members("h1", "pending") == {"h1:test:a", "h1:test:b"}
    assert jobs.members("h1", "done") == set()
    assert jobs.retry(record) is False

    assert take(jobs, "h1:test:a", "w2", "t2")
    assert jobs.finish(found(jobs, "h1:test:a"), "t2", "crash")
    assert jobs.retry(record) is True
    assert found(jobs, "h1:test:a").attempts == 2


@pytest.mark.feature("lab-lease-class-order")
def test_a_more_urgent_rank_sorts_ahead_of_work_enqueued_earlier(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("q1"), unit("q2")], "merge", {}, rank=2)
    jobs.enqueue([unit("b")], "sweep", {}, rank=4)
    jobs.enqueue([unit("p1"), unit("p2")], "pull", {}, rank=1)
    jobs.enqueue([unit("x")], "fix", {}, rank=0)
    jobs.enqueue([unit("q3")], "merge", {}, rank=2)

    assert jobs.pending() == [
        "fix:test:x",
        "pull:test:p1",
        "pull:test:p2",
        "merge:test:q1",
        "merge:test:q2",
        "merge:test:q3",
        "sweep:test:b",
    ]
    assert [found(jobs, job).rank for job in ("fix:test:x", "pull:test:p1", "merge:test:q3", "sweep:test:b")] == [
        0,
        1,
        2,
        4,
    ]


@pytest.mark.feature("lab-lease-class-order")
def test_an_unranked_job_keeps_its_counter_score_and_sorts_after_every_ranked_one(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("old")], "h1", {})
    jobs.enqueue([unit("sweep")], "h2", {}, rank=queue.RANKS - 1)

    assert jobs.pending() == ["h2:test:sweep", "h1:test:old"]
    assert jobs.client.zscore(f"{queue.PREFIX}pending", "h1:test:old") == 1
    assert jobs.client.zscore(f"{queue.PREFIX}pending", "h2:test:sweep") == 2 - queue.BAND
    assert found(jobs, "h1:test:old").rank == queue.UNRANKED == queue.RANKS


@pytest.mark.feature("lab-lease-class-order")
def test_a_job_enqueued_before_ranks_existed_sorts_after_ranked_work_and_moves_under_a_rank(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("old"), unit("kept")], "h1", {})
    for job in ("h1:test:old", "h1:test:kept"):
        jobs.client.hdel(f"{queue.PREFIX}job:{job}", "rank")
    jobs.enqueue([unit("p")], "pull", {}, rank=1)

    assert found(jobs, "h1:test:old").rank == queue.UNRANKED
    assert jobs.pending() == ["pull:test:p", "h1:test:old", "h1:test:kept"]

    assert jobs.enqueue([unit("kept")], "h1", {}, rank=0) == []

    assert jobs.pending() == ["h1:test:kept", "pull:test:p", "h1:test:old"]
    assert jobs.client.zscore(f"{queue.PREFIX}pending", "h1:test:kept") == 2 - queue.RANKS * queue.BAND
    assert found(jobs, "h1:test:kept").rank == 0


@pytest.mark.feature("lab-lease-class-order")
def test_a_reaped_or_retried_job_keeps_its_rank(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b")], "pull", {}, rank=1)
    jobs.enqueue([unit("q")], "merge", {}, rank=2)
    assert take(jobs, "pull:test:a")

    assert jobs.reap(found(jobs, "pull:test:a"), 100, 1) == "pending"

    assert jobs.pending() == ["pull:test:a", "pull:test:b", "merge:test:q"]
    assert take(jobs, "pull:test:b")
    record = found(jobs, "pull:test:b")
    assert jobs.finish(record, "tok", "crash")

    assert jobs.retry(record) is True

    assert jobs.pending() == ["pull:test:a", "pull:test:b", "merge:test:q"]
    assert (found(jobs, "pull:test:a").rank, found(jobs, "pull:test:b").rank) == (1, 1)


@pytest.mark.feature("lab-reaped-unit-leases-next")
def test_reaped_jobs_lease_next_in_their_class_in_reap_order_and_a_retried_one_last(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("x")], "fix", {}, rank=0)
    jobs.enqueue([unit(key) for key in "abcde"], "pull", {}, rank=1)
    jobs.enqueue([unit("q")], "merge", {}, rank=2)
    for key in "cad":
        assert take(jobs, f"pull:test:{key}")
    assert jobs.finish(found(jobs, "pull:test:d"), "tok", "crash")

    for key in "ca":
        assert jobs.reap(found(jobs, f"pull:test:{key}"), 100, 1) == "pending"
    assert jobs.retry(found(jobs, "pull:test:d")) is True

    order = ["fix:test:x", *(f"pull:test:{key}" for key in "cabed"), "merge:test:q"]
    assert jobs.pending() == order
    assert jobs.pending() == order


@pytest.mark.feature("lab-reaped-unit-leases-next")
def test_a_reaped_mutation_job_leads_the_mutation_jobs_and_stays_behind_the_rest_of_its_class(
    jobs: queue.Queue,
) -> None:
    jobs.enqueue([unit("m", kind="mutant"), unit("n", kind="mutant")], "pull", {}, rank=1)
    jobs.enqueue([unit("a")], "pull", {}, rank=1)
    jobs.enqueue([unit("q")], "merge", {}, rank=2)
    assert take(jobs, "pull:mutant:n")

    assert jobs.reap(found(jobs, "pull:mutant:n"), 100, 1) == "pending"

    assert jobs.pending() == ["pull:test:a", "pull:mutant:n", "pull:mutant:m", "merge:test:q"]


@pytest.mark.feature("lab-reaped-unit-leases-next")
def test_a_reaped_job_takes_the_class_it_is_given_and_keeps_its_mark_when_that_is_its_own(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("m", kind="mutant")], "pull", {}, rank=1)
    jobs.enqueue([unit("g")], "merged", {}, rank=2)
    jobs.demote("merged")
    for job in ("pull:mutant:m", "merged:test:g"):
        assert take(jobs, job)
    jobs.enqueue([unit("q")], "merge", {}, rank=2)
    jobs.enqueue([unit("d")], "dev", {}, rank=3)

    assert jobs.reap(found(jobs, "merged:test:g"), 100, 1, rank=2) == "pending"
    assert jobs.reap(found(jobs, "pull:mutant:m"), 100, 1, rank=3) == "pending"

    assert jobs.pending() == ["merge:test:q", "merged:test:g", "pull:mutant:m", "dev:test:d"]
    marks = [jobs.client.hmget(f"{queue.PREFIX}job:{job}", ["rank", "lag"]) for job in jobs.pending()[1:3]]
    assert marks == [["2", str(queue.LAG)], ["3", None]]


@pytest.mark.feature("lab-lease-class-order")
def test_a_more_urgent_enqueue_moves_a_pending_job_and_leaves_a_leased_one(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b"), unit("c")], "h1", {}, rank=3)
    jobs.enqueue([unit("p")], "fix", {}, rank=0)
    assert take(jobs, "h1:test:a")

    assert jobs.enqueue([unit("a"), unit("c")], "h1", {}, rank=0) == []

    assert jobs.pending() == ["h1:test:c", "fix:test:p", "h1:test:b"]
    assert (found(jobs, "h1:test:c").rank, found(jobs, "h1:test:b").rank) == (0, 3)
    leased = found(jobs, "h1:test:a")
    assert (leased.state, leased.rank) == ("leased", 3)
    assert jobs.members("h1", "pending") == {"h1:test:b", "h1:test:c"}

    assert jobs.enqueue([unit("c")], "h1", {}, rank=4) == []

    assert jobs.pending() == ["h1:test:c", "fix:test:p", "h1:test:b"]
    assert found(jobs, "h1:test:c").rank == 0


@pytest.mark.feature("lab-lease-class-order")
def test_a_more_urgent_enqueue_leaves_a_finished_job_alone(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "h1", {}, rank=3)
    assert take(jobs, "h1:test:a")
    assert jobs.finish(found(jobs, "h1:test:a"), "tok", "failed")

    assert jobs.enqueue([unit("a")], "h1", {}, rank=1) == []

    finished = found(jobs, "h1:test:a")
    assert (finished.state, finished.rank) == ("done", 3)
    assert jobs.pending() == []


@pytest.mark.feature("lab-lease-class-order")
def test_the_lease_order_is_read_in_pages_that_a_claim_between_them_cannot_shift(
    jobs: queue.Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = jobs.enqueue([unit(str(number)) for number in range(queue.PAGE * 2)], "h1", {}, rank=1)
    pages: list[int] = []
    read = jobs.jobs

    def counted(wanted: Sequence[str]) -> Iterator[queue.Job | None]:
        pages.append(len(wanted))
        return read(wanted)

    monkeypatch.setattr(jobs, "jobs", counted)
    walk = jobs.waiting()

    assert next(walk)[0] == names[0]
    assert pages == [queue.PAGE]
    assert take(jobs, names[0])
    assert [name for name, _ in walk] == names[1:]
    assert pages == [queue.PAGE, queue.PAGE]
    assert [name for name, _ in jobs.waiting()] == names[1:]


@pytest.mark.feature("lab-lease-live-groups-first")
def test_a_demoted_head_sorts_after_every_live_unit_of_the_queue_class_and_before_the_next_class(
    jobs: queue.Queue,
) -> None:
    jobs.enqueue([unit("m1"), unit("m2")], "merged", {}, rank=2)
    jobs.enqueue([unit("l1")], "live", {}, rank=2)
    jobs.enqueue([unit("r")], "promote", {}, rank=3)
    jobs.enqueue([unit("p")], "pull", {}, rank=1)

    assert jobs.demote("merged") == ["merged:test:m1", "merged:test:m2"]
    jobs.enqueue([unit("l2")], "live", {}, rank=2)

    assert jobs.pending() == [
        "pull:test:p",
        "live:test:l1",
        "live:test:l2",
        "merged:test:m1",
        "merged:test:m2",
        "promote:test:r",
    ]
    assert [found(jobs, job).rank for job in ("merged:test:m1", "merged:test:m2")] == [2, 2]


@pytest.mark.feature("lab-lease-live-groups-first")
def test_a_reaped_or_retried_unit_of_a_demoted_head_goes_back_behind_live_units_enqueued_after_it(
    jobs: queue.Queue,
) -> None:
    jobs.enqueue([unit("a"), unit("b"), unit("c")], "merged", {}, rank=2)
    assert take(jobs, "merged:test:a")
    assert take(jobs, "merged:test:b")
    assert jobs.finish(found(jobs, "merged:test:b"), "tok", "crash")

    assert jobs.demote("merged") == ["merged:test:a", "merged:test:b", "merged:test:c"]
    jobs.enqueue([unit("l")], "live", {}, rank=2)
    assert jobs.reap(found(jobs, "merged:test:a"), 100, 1) == "pending"
    assert jobs.retry(found(jobs, "merged:test:b")) is True
    jobs.enqueue([unit("k")], "later", {}, rank=2)

    assert jobs.pending() == ["live:test:l", "later:test:k", "merged:test:a", "merged:test:c", "merged:test:b"]


@pytest.mark.feature("lab-lease-live-groups-first")
def test_a_second_demote_marks_nothing_through_plain_pipelines_and_leaves_the_heads_units_of_other_classes_in_place(
    jobs: queue.Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = f"{queue.PREFIX}pending"
    jobs.enqueue([unit("x")], "merged", {}, rank=1)
    jobs.enqueue([unit("p")], "pull", {}, rank=1)
    jobs.enqueue([unit("q")], "merged", {}, rank=2)
    jobs.enqueue([unit("l")], "live", {}, rank=2)
    jobs.enqueue([unit("r")], "merged", {}, rank=3)
    jobs.enqueue([unit("s")], "promote", {}, rank=3)
    before = {job: jobs.client.zscore(pending, job) for job in ("merged:test:x", "merged:test:r")}
    placed = jobs.client.zscore(pending, "merged:test:q")
    opened: list[tuple[tuple[object, ...], dict[str, object]]] = []
    pipeline = jobs.client.pipeline

    def piped(*args: object, **options: object) -> object:
        opened.append((args, options))
        return pipeline(*args, **options)

    monkeypatch.setattr(jobs.client, "pipeline", piped)

    assert jobs.demote("merged") == ["merged:test:q"]
    assert jobs.demote("merged") == []

    assert jobs.pending() == [
        "merged:test:x",
        "pull:test:p",
        "live:test:l",
        "merged:test:q",
        "merged:test:r",
        "promote:test:s",
    ]
    assert {job: jobs.client.zscore(pending, job) for job in before} == before
    assert jobs.client.zscore(pending, "merged:test:q") == placed + queue.LAG
    assert jobs.client.hget(f"{queue.PREFIX}job:merged:test:x", "lag") is None
    assert opened == [((), {"transaction": False})] * 4


@pytest.mark.feature("lab-lease-live-groups-first")
def test_a_demoted_job_a_more_urgent_class_enqueues_again_leaves_its_lag_behind(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a")], "merged", {}, rank=2)
    jobs.enqueue([unit("p")], "pull", {}, rank=1)
    assert jobs.demote("merged") == ["merged:test:a"]

    assert jobs.enqueue([unit("a")], "merged", {}, rank=0) == []

    assert jobs.pending() == ["merged:test:a", "pull:test:p"]
    assert jobs.client.hget(f"{queue.PREFIX}job:merged:test:a", "lag") is None
    assert found(jobs, "merged:test:a").rank == 0


@pytest.mark.feature("lab-pull-mutation-capacity")
def test_a_lagged_job_sorts_after_every_unlagged_job_of_its_rank_and_keeps_its_lag_when_retried(
    jobs: queue.Queue,
) -> None:
    assert jobs.enqueue([unit("m", kind="mutant")], "pull", {}, rank=1) == ["pull:mutant:m"]
    assert jobs.enqueue([unit("m", kind="mutant")], "pull", {}, rank=1) == []
    jobs.enqueue([unit("q")], "merge", {}, rank=2)
    jobs.enqueue([unit("p")], "later", {}, rank=1)
    jobs.enqueue([unit("x")], "fix", {}, rank=0)

    assert jobs.pending() == ["fix:test:x", "later:test:p", "pull:mutant:m", "merge:test:q"]
    assert jobs.client.hget(f"{queue.PREFIX}job:pull:mutant:m", "lag") == str(queue.LAG)
    assert jobs.client.hget(f"{queue.PREFIX}job:later:test:p", "lag") is None
    assert take(jobs, "pull:mutant:m")
    record = found(jobs, "pull:mutant:m")
    assert jobs.finish(record, "tok", "crash")
    assert jobs.retry(record) is True
    jobs.enqueue([unit("r")], "last", {}, rank=1)

    assert jobs.pending() == ["fix:test:x", "later:test:p", "last:test:r", "pull:mutant:m", "merge:test:q"]


@pytest.mark.feature("lab-pull-mutation-capacity")
def test_mutation_jobs_that_waited_before_dev_move_behind_it_and_a_dev_grade_takes_them_forward(
    jobs: queue.Queue,
) -> None:
    jobs.enqueue([unit("m", kind="mutant"), unit("l", kind="mutant"), unit("p")], "pull", {}, rank=1)
    jobs.enqueue([unit("s", kind="stats")], "fix", {}, rank=0)
    jobs.enqueue([unit("a")], "audit", {}, rank=4)
    jobs.enqueue([unit("d", kind="mutant"), unit("t")], "dev", {}, rank=3)
    assert take(jobs, "pull:mutant:l")

    assert set(jobs.defer({})) == {"pull:mutant:m", "pull:mutant:l", "fix:stats:s"}
    dev = ["pull:test:p", "dev:mutant:d", "dev:test:t"]
    assert jobs.pending() == [*dev, "pull:mutant:m", "fix:stats:s", "audit:test:a"]
    assert jobs.client.hmget(f"{queue.PREFIX}job:pull:mutant:m", ["rank", "lag"]) == ["4", None]
    assert jobs.reap(found(jobs, "pull:mutant:l"), 100, 1) == "pending"
    assert jobs.pending() == [*dev, "pull:mutant:l", "pull:mutant:m", "fix:stats:s", "audit:test:a"]
    assert jobs.defer({}) == []

    jobs.enqueue([unit("m", kind="mutant")], "pull", {}, rank=3)
    assert jobs.pending()[:4] == ["pull:test:p", "pull:mutant:m", *dev[1:]]


@pytest.mark.feature("lab-pull-mutation-capacity")
@pytest.mark.parametrize("kind", ["stats", "mutant"])
@pytest.mark.parametrize("previous", [None, 3])
def test_mutation_lag_is_visible_when_enqueue_returns_from_redis(
    jobs: queue.Queue, monkeypatch: pytest.MonkeyPatch, kind: str, previous: int | None
) -> None:
    mutation = unit("m", kind=kind)
    target = f"pull:{kind}:m"
    if previous is not None:
        jobs.enqueue([mutation], "pull", {}, rank=previous)
    enqueue = jobs._enqueue
    observed: list[list[str]] = []

    def published(*, keys: list[str], args: list[object], client: object) -> int:
        added = int(enqueue(keys=keys, args=args))
        if args[0] == target:
            jobs.enqueue([unit("p")], "ordinary", {}, rank=1)
            observed.append(jobs.pending())
        return added

    monkeypatch.setattr(jobs, "_enqueue", published)
    jobs.enqueue([mutation], "pull", {}, rank=1)

    assert observed == [["ordinary:test:p", target]]


@pytest.mark.feature("lab-pull-mutation-capacity")
@pytest.mark.parametrize("kind", ["stats", "mutant"])
def test_interrupted_mutation_enqueue_keeps_its_lag_on_replay_and_replacement(
    jobs: queue.Queue, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    mutation = unit("m", kind=kind)
    target = f"pull:{kind}:m"
    enqueue = jobs._enqueue

    def interrupted(*, keys: list[str], args: list[object], client: object) -> int:
        enqueue(keys=keys, args=args)
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_enqueue", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            jobs.enqueue([mutation], "pull", {}, rank=1)
    assert jobs.enqueue([mutation], "pull", {}, rank=1) == []
    jobs.enqueue([unit("p")], "ordinary", {}, rank=1)
    assert jobs.pending() == ["ordinary:test:p", target]
    assert take(jobs, target)
    assert jobs.finish(found(jobs, target), "tok", "crash")
    assert jobs.enqueue([mutation], "pull", {}, rank=1) == [target]
    jobs.enqueue([unit("p")], "newer", {}, rank=1)
    assert jobs.pending() == ["ordinary:test:p", "newer:test:p", target]


def test_every_key_carries_the_lab_prefix(jobs: queue.Queue, client) -> None:
    jobs.enqueue([unit("a"), unit("b")], "h1", {})
    assert take(jobs, "h1:test:a")
    assert jobs.finish(found(jobs, "h1:test:a"), "tok", "passed")

    keys = set(client.keys("*"))

    assert keys == {
        "agentihooks-ci:queue:seq",
        "agentihooks-ci:queue:pending",
        "agentihooks-ci:queue:head:h1:pending",
        "agentihooks-ci:queue:head:h1:done",
        "agentihooks-ci:queue:job:h1:test:a",
        "agentihooks-ci:queue:job:h1:test:b",
    }


def test_missing_job_reads_none(jobs: queue.Queue) -> None:
    assert jobs.job("h1:test:none") is None
    assert jobs.token("h1:test:none") == ""


@pytest.mark.feature("lab-scheduler-service")
def test_leased_lists_each_leased_job_and_offers_keep_each_workers_latest_free_slots(jobs: queue.Queue) -> None:
    ids = jobs.enqueue([unit("a"), unit("b"), unit("c")], "h1", {})
    assert jobs.leased() == [] and jobs.offers(0) == {}
    assert jobs.claim(found(jobs, ids[2]), "w1", "t1", 900, 0)
    assert jobs.claim(found(jobs, ids[0]), "w1", "t2", 500, 0)
    assert jobs.claim(found(jobs, ids[1]), "w2", "t3", 700, 0)
    assert jobs.leased() == [ids[0], ids[1], ids[2]]
    assert jobs.finish(found(jobs, ids[0]), "t2", "passed")
    assert jobs.leased() == [ids[1], ids[2]]
    jobs.offer("w1", 3, 1000)
    jobs.offer("w2", 0, 1100)
    jobs.offer("w1", 1, 1200)
    assert jobs.offers(1100) == {"w1": (1, 1200), "w2": (0, 1100)}
    assert jobs.offers(1101) == {"w1": (1, 1200)}
    assert jobs.offers(0) == {"w1": (1, 1200), "w2": (0, 1100)}
    assert jobs.prune(1100) == 0
    assert jobs.prune(1101) == 1
    assert jobs.offers(0) == {"w1": (1, 1200)}
    jobs.offer("w3", 2, 900)
    jobs.offer("w3", 5, 1300)
    assert jobs.prune(1201) == 1
    assert jobs.offers(0) == {"w3": (5, 1300)}


@pytest.mark.feature("lab-scheduler-pass-moves-changed-grades")
def test_states_reads_each_job_state_in_order_through_plain_pipelines_and_a_missing_job_reads_none(
    jobs: queue.Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = jobs.enqueue([unit("a"), unit("b"), unit("c")], "h1", {})
    assert jobs.claim(found(jobs, ids[1]), "w1", "t1", 900, 0)
    assert jobs.claim(found(jobs, ids[2]), "w1", "t2", 900, 0)
    assert jobs.finish(found(jobs, ids[2]), "t2", "passed")
    opened: list[tuple[tuple[object, ...], dict[str, object]]] = []
    pipeline = jobs.client.pipeline

    def piped(*args: object, **options: object) -> object:
        opened.append((args, options))
        return pipeline(*args, **options)

    monkeypatch.setattr(jobs.client, "pipeline", piped)
    assert jobs.states([ids[2], "h1:test:none", ids[0], ids[1]]) == ["done", None, "pending", "leased"]
    assert jobs.states([]) == []
    assert opened == [((), {"transaction": False})] * 2


@pytest.mark.feature("lab-scheduler-pass-moves-changed-grades")
def test_jobs_stand_where_a_grade_left_them_until_one_is_leased_finished_or_gone(jobs: queue.Queue) -> None:
    waiting, running, ended = jobs.enqueue([unit("a"), unit("b"), unit("c")], "h1", {})
    before = jobs.places()
    assert jobs.stand([waiting, running, ended], [], before)
    assert jobs.claim(found(jobs, running), "w1", "t1", 900, 0)
    assert jobs.claim(found(jobs, ended), "w1", "t2", 900, 0)
    assert not jobs.stand([running], [], before)
    assert jobs.finish(found(jobs, ended), "t2", "passed")
    places = jobs.places()
    assert places == queue.Places(frozenset({waiting}), frozenset())
    assert jobs.stand([waiting], [running], places)
    assert not jobs.stand([running], [], places)
    assert not jobs.stand([], [running, ended], places)
    assert not jobs.stand([waiting, "h1:test:none"], [], places)
    assert not jobs.stand([], ["h1:test:none"], places)
    assert jobs.reap(found(jobs, running), 1000, 1) == "pending"
    assert jobs.stand([], [running], jobs.places())
    assert jobs.stand([], [], queue.Places(frozenset(), frozenset()))


@pytest.mark.feature("lab-scheduler-pass-moves-changed-grades")
def test_a_record_lost_while_its_job_stays_pending_or_leased_is_found_a_few_records_a_time(
    jobs: queue.Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = jobs.enqueue([unit(name) for name in "abcde"], "h1", {})
    assert jobs.claim(found(jobs, ids[1]), "w1", "t1", 900, 0)
    jobs.client.delete(f"{queue.PREFIX}job:{ids[1]}", f"{queue.PREFIX}job:{ids[4]}")
    monkeypatch.setattr(queue, "CHECKED", 2)
    looks = [jobs.places() for _ in range(4)]
    assert [places.gone for places in looks] == [{ids[1]}, set(), {ids[4]}, {ids[1]}]
    assert not jobs.stand([], [ids[1]], looks[0])
    assert not jobs.stand([ids[4]], [], looks[2])
    assert jobs.stand([ids[0], ids[2], ids[3]], [], looks[0])
