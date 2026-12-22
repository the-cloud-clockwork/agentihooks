from typing import Any

import pytest

from scripts.ci_lab import queue
from tests.ci_lab.test_queue import client as client
from tests.ci_lab.test_queue import found, take, unit
from tests.ci_lab.test_queue import jobs as jobs


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_exact_retirement_drops_only_selected_pending_jobs(jobs: queue.Queue) -> None:
    jobs.enqueue([unit("a"), unit("b"), unit("c")], "old", {})
    assert take(jobs, "old:test:b")
    assert getattr(jobs, "retire")(["old:test:a", "old:test:b", "absent:test:z"]) == ["old:test:a"]
    assert jobs.pending() == ["old:test:c"]
    assert jobs.members("old", "pending") == {"old:test:c"}
    assert found(jobs, "old:test:b").state == "leased"
    assert jobs.token("old:test:b") == "tok"
    assert jobs.job("absent:test:z") is None
    assert getattr(jobs, "retire")(["old:test:a"]) == []


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize("call", ["drop", "supersede", "retire", "retain", "enqueue"])
def test_a_large_head_goes_in_transactions_of_400_jobs_and_a_second_call_ends_one_that_stopped(
    jobs: queue.Queue, monkeypatch: pytest.MonkeyPatch, call: str
) -> None:
    units = [unit(f"u{number}") for number in range(900)]
    names = sorted(jobs.enqueue(units, "old", {}))
    leased = names[0]
    assert take(jobs, leased)
    if call == "retain":
        for name in names:
            jobs.client.hset(f"{queue.PREFIX}job:{name}", "retired", "1")
    sizes: list[int] = []
    opened = jobs.client.pipeline

    def pipeline(transaction: bool) -> Any:
        pipe = opened(transaction=transaction)
        run = pipe.execute

        def execute() -> Any:
            if len(sizes) == 1:
                sizes.append(0)
                raise ConnectionError("stopped")
            sizes.append(len(pipe.command_stack))
            return run()

        monkeypatch.setattr(pipe, "execute", execute)
        return pipe

    monkeypatch.setattr(jobs.client, "pipeline", pipeline)

    def again() -> Any:
        if call == "enqueue":
            return jobs.enqueue(units, "new", {})
        return getattr(jobs, call)("old" if call in {"drop", "supersede"} else names)

    with pytest.raises(ConnectionError, match="stopped"):
        again()
    left = jobs.members("old", "pending")
    second = again()

    assert max(sizes) == 400
    if call == "retain":
        assert not any(jobs.client.hexists(f"{queue.PREFIX}job:{name}", "retired") for name in names)
    elif call == "enqueue":
        added = [f"new:test:{one.key}" for one in units]
        assert second == added[400:]
        assert jobs.pending()[len(left) :] == added
    else:
        assert len(left) == (500 if call == "retire" else 499)
        assert set(second) == left
        assert jobs.pending() == []
    assert found(jobs, leased).state == "leased"


@pytest.mark.feature("lab-obsolete-merged-retirement")
def test_a_claim_during_retirement_keeps_its_lease(jobs: queue.Queue, monkeypatch: pytest.MonkeyPatch) -> None:
    jobs.enqueue([unit("race")], "old", {})
    original = jobs._retire

    def raced(*, keys: list[str], args: list[str], client: object) -> object:
        assert take(jobs, args[0])
        return original(keys=keys, args=args, client=client)

    monkeypatch.setattr(jobs, "_retire", raced)
    assert jobs.retire(["old:test:race"]) == []
    assert found(jobs, "old:test:race").state == "leased"
    assert jobs.token("old:test:race") == "tok"
    assert jobs.members("old", "leased") == {"old:test:race"}
    assert jobs.pending() == []


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize("retain", [False, True])
def test_reap_rechecks_retirement_before_requeue(jobs: queue.Queue, retain: bool) -> None:
    jobs.enqueue([unit("a")], "old", {})
    assert take(jobs, "old:test:a")
    getattr(jobs, "retire")(["old:test:a"])
    if retain:
        getattr(jobs, "retain")(["old:test:a"])
    assert jobs.reap(found(jobs, "old:test:a"), 101, 3) == ("pending" if retain else "lost")
    assert jobs.pending() == (["old:test:a"] if retain else [])


@pytest.mark.feature("lab-obsolete-merged-retirement")
@pytest.mark.parametrize("retain", [False, True])
def test_retry_rechecks_retirement_after_successful_late_finish(jobs: queue.Queue, retain: bool) -> None:
    jobs.enqueue([unit("a")], "old", {})
    assert take(jobs, "old:test:a")
    getattr(jobs, "retire")(["old:test:a"])
    assert jobs.finish(found(jobs, "old:test:a"), "tok", "passed")
    if retain:
        getattr(jobs, "retain")(["old:test:a"])
    assert jobs.retry(found(jobs, "old:test:a")) is retain
    assert jobs.pending() == (["old:test:a"] if retain else [])
