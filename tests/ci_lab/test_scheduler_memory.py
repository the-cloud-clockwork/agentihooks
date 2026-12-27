import weakref
from collections.abc import Callable
from typing import Any

import pytest

from scripts.ci_lab import queue, scheduler
from scripts.ci_lab.manifests import FetchPending
from scripts.ci_lab.unit_limits import TAKES
from scripts.swarm_ledger.repository import heap
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, _spend, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab


@pytest.mark.feature("lab-scheduler-memory")
def test_a_pass_and_a_load_hold_one_parsed_live_grade_at_a_time_however_many_grades_hold_units(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    heads = [f"{number:x}" * 40 for number in range(1, 6)]
    run = lab({head: plan({"lint": (unit(number),)}) for number, head in enumerate(heads, 1)})
    _spend(run)
    for head in heads:
        run.push(head, lane=f"sweep-{head[0]}", event="backfill")
    run.tick(1000)
    assert [slot.held for grade in run.grades() for slot in grade.units.values()] == [True] * len(heads)
    alive: list[weakref.ref[scheduler.State]] = []
    sizes: list[int] = []
    parse = scheduler._parse

    def counted(raw: str | bytes) -> scheduler.State:
        state = parse(raw)
        alive.append(weakref.ref(state))
        sizes.append(sum(ref() is not None for ref in alive))
        return state

    monkeypatch.setattr(scheduler, "_parse", counted)
    assert run.tick(1100) == []
    run.engine.load(1100)
    run.engine.grades_of(heads[0])
    assert sizes and max(sizes) <= 2


@pytest.mark.feature("lab-load-reads-changes")
def test_a_load_opens_no_transaction_and_counts_no_job_whose_record_is_gone(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    units = tuple(unit(number) for number in range(1, 101))
    run = lab({HEAD_A: plan({"lint": units})})
    run.push(HEAD_A)
    run.tick(1000)
    assert len(run.lease(slots=4, ttl_ms=10**6)) == 4
    client = run.lab.client
    client.hset(f"{queue.PREFIX}job:{scheduler.job_id(HEAD_A, units[-1])}", "slots", 3)
    client.delete(f"{queue.PREFIX}job:{scheduler.job_id(HEAD_A, units[-2])}")
    opened: list[dict[str, Any]] = []
    pipeline = client.pipeline

    def piped(**options: Any) -> Any:
        opened.append(options)
        return pipeline(**options)

    monkeypatch.setattr(client, "pipeline", piped)
    load = run.engine.load(1001 + TAKES["static"].limit * 1000)
    assert opened and all(options == {"transaction": False} for options in opened)
    assert (load.pending_slots, load.slots_busy, load.overdue) == ({"promotion": 97}, 4, {"static": 4})


@pytest.mark.feature("lab-start-gives-memory-back")
def test_a_pass_gives_freed_memory_back_once_after_the_heads_it_started_and_never_without_one(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)}), HEAD_B: plan({"lint": (unit(2),)})})
    trims: list[tuple[int, bool]] = []

    def trimmed(pad: int) -> None:
        trims.append((pad, all(run.engine.grades_of(head) for head in (HEAD_A, HEAD_B))))

    monkeypatch.setattr(heap, "TRIM", trimmed)
    run.tick(1000)
    assert trims == []
    run.push(HEAD_A, lane="first")
    run.push(HEAD_B, lane="second")
    run.tick(2000)
    assert trims == [(0, True)]
    run.tick(3000)
    assert trims == [(0, True)]


@pytest.mark.feature("lab-start-gives-memory-back")
def test_a_pass_that_only_holds_a_head_for_its_manifest_gives_nothing_back(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = lab({HEAD_A: plan({"lint": (unit(1),)})})
    trims: list[int] = []
    monkeypatch.setattr(heap, "TRIM", trims.append)

    def pending(request: object) -> None:
        raise FetchPending("the manifest is still fetching")

    run.push(HEAD_A)
    with monkeypatch.context() as fetching:
        fetching.setattr(run.lab.expander, "expand", pending)
        assert f"holding {HEAD_A}: the manifest is still fetching" in run.tick(1000)
    assert trims == []
    run.tick(2000)
    assert trims == [0]
