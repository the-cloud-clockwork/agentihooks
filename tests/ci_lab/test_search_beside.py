from collections.abc import Callable, Mapping
from concurrent.futures import wait
from dataclasses import dataclass, field, replace
from threading import Event
from typing import Any

import pytest

from scripts.ci_lab import reconciliation, scheduler
from scripts.ci_lab.webhooks import CLOSED, HeadEvent
from scripts.storage.errors import StoreSilent
from tests.ci_lab.test_scheduler import ACTOR, BASE, HEAD_A, HEAD_B, REPO, SLUG, Run, pull_plan, unit
from tests.ci_lab.test_scheduler_reconciliation import MERGE, NOW, FakeReader, _pull
from tests.ci_lab.test_scheduler_reconciliation import lab as _lab

lab = _lab
WAIT_S = 20.0


@dataclass
class SlowReader(FakeReader):
    """A reader whose listing of open pull requests answers only once released."""

    released: Event = field(default_factory=Event)

    def __call__(self, repo: str) -> list[Mapping[str, Any]]:
        found = super().__call__(repo)
        assert self.released.wait(WAIT_S)
        return found


def missed() -> SlowReader:
    return SlowReader({SLUG: [_pull(HEAD_A, NOW - 1000)]}, {HEAD_A: NOW - 1000})


def beside(lab: Callable[..., Run], reader: SlowReader, quiet_ms: int = 0) -> Run:
    run = lab({head: pull_plan({"lint": (unit(1),)}) for head in (HEAD_A, HEAD_B)}, reader, quiet_ms=quiet_ms)
    run.engine.ports = replace(run.engine.ports, merges=lambda repo, number, head: (MERGE, BASE))
    run.engine.reconciliation.beside = True
    return run


def settle(run: Run, reader: SlowReader) -> None:
    reader.released.set()
    searching = run.engine.reconciliation.searching
    assert searching is not None
    assert not wait([searching], WAIT_S).not_done


def deliver(run: Run, head: str, sent_ms: int, action: str = "synchronize") -> None:
    event = HeadEvent("pull_request", REPO, head, BASE, ACTOR, action, "feature", 7, sent_ms)
    run.lab.inbox.pending.append(scheduler.Head(event, "feature"))


@pytest.mark.feature("lab-searches-missed-heads-beside-the-pass")
def test_a_slow_search_holds_no_pass_and_the_next_pass_takes_in_what_it_found(lab: Callable[..., Run]) -> None:
    reader = missed()
    run = beside(lab, reader, quiet_ms=10_000)
    run.push(HEAD_B, lane="other", event="pull_request", action="opened")
    assert run.tick(NOW) == [f"received {HEAD_B} on other"]
    settle(run, reader)
    assert run.tick(NOW + 2000) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"received {HEAD_A} on feature",
    ]
    assert run.tick(NOW + 4000) == []


@pytest.mark.feature("lab-searches-missed-heads-beside-the-pass")
def test_no_search_starts_while_one_runs_or_before_its_cadence(lab: Callable[..., Run]) -> None:
    reader = missed()
    run = beside(lab, reader, quiet_ms=10_000_000)
    run.tick(NOW)
    first = run.engine.reconciliation.searching
    run.tick(NOW + reconciliation.CADENCE_MS)
    assert run.engine.reconciliation.searching is first
    settle(run, reader)
    run.tick(NOW + reconciliation.CADENCE_MS + 1)
    assert reader.listed == [SLUG]
    assert run.engine.reconciliation.searching is None
    run.tick(NOW + reconciliation.CADENCE_MS + 2)
    settle(run, reader)
    assert reader.listed == [SLUG, SLUG]
    run.tick(NOW + reconciliation.CADENCE_MS + 3)
    run.tick(NOW + 2 * reconciliation.CADENCE_MS + 1)
    assert run.engine.reconciliation.searching is None


@pytest.mark.feature("lab-searches-missed-heads-beside-the-pass")
def test_a_head_delivered_and_graded_while_the_search_runs_is_graded_once(lab: Callable[..., Run]) -> None:
    reader = missed()
    run = beside(lab, reader)
    run.cache(unit(1))
    run.tick(NOW)
    deliver(run, HEAD_A, NOW)
    assert any(action.startswith("completed ") for action in run.tick(NOW + 1000))
    settle(run, reader)
    assert run.tick(NOW + 2000) == []
    assert [grade.head for grade in run.grades()] == [HEAD_A]
    assert run.lab.poster.moves(HEAD_A, scheduler.REQUIRED) == [("completed", "success")]


@pytest.mark.feature("lab-searches-missed-heads-beside-the-pass")
def test_a_found_head_does_not_replace_a_newer_head_delivered_while_the_search_ran(lab: Callable[..., Run]) -> None:
    reader = missed()
    run = beside(lab, reader, quiet_ms=10_000)
    run.tick(NOW)
    deliver(run, HEAD_B, NOW)
    assert run.tick(NOW + 1000) == [f"received {HEAD_B} on feature"]
    settle(run, reader)
    assert run.tick(NOW + 2000) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"left out {HEAD_A} on feature: a newer event of its lane came before it",
    ]


@pytest.mark.feature("lab-searches-missed-heads-beside-the-pass")
def test_the_head_of_a_pull_request_closed_while_the_search_ran_is_left_out(lab: Callable[..., Run]) -> None:
    reader = missed()
    run = beside(lab, reader, quiet_ms=10_000)
    run.tick(NOW)
    deliver(run, HEAD_A, NOW, CLOSED)
    run.tick(NOW + 1000)
    settle(run, reader)
    assert run.tick(NOW + 2000) == [
        f"reconciled {HEAD_A} of {REPO}#7: no head event reached the lab",
        f"left out {HEAD_A} on feature: a newer event of its lane came before it",
    ]
    assert run.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-searches-missed-heads-beside-the-pass")
def test_a_store_error_of_the_search_ends_the_next_pass_and_a_later_search_finds_the_head(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = missed()
    run = beside(lab, reader, quiet_ms=10_000)

    def silent(repo: str, head: str) -> bool:
        raise StoreSilent("Timeout reading from socket")

    with monkeypatch.context() as patched:
        patched.setattr(run.engine, "_known", silent)
        run.tick(NOW)
        settle(run, reader)
    with pytest.raises(StoreSilent):
        run.tick(NOW + 1000)
    run.tick(NOW + reconciliation.CADENCE_MS)
    settle(run, reader)
    assert f"received {HEAD_A} on feature" in run.tick(NOW + reconciliation.CADENCE_MS + 1000)
