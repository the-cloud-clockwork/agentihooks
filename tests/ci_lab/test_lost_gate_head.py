"""A gate head whose event never reached the CI lab is found among the gate runs in progress and graded all the same."""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

import pytest

from scripts.ci_lab import control, open_pulls, reconciliation, scheduler
from scripts.ci_lab.intake import RECONCILE
from scripts.ci_lab.manifests import FetchRefused, FetchUnanswered
from scripts.ci_lab.webhooks import GATE, HeadEvent
from tests.ci_lab.test_gate_head import recorded
from tests.ci_lab.test_scheduler import ACTOR, BASE, HEAD_A, HEAD_B, REPO, SLUG, Consumer, Run, plan, unit
from tests.ci_lab.test_scheduler_reconciliation import NOW, FakeReader, _pull, _restarted
from tests.ci_lab.test_scheduler_reconciliation import lab as lab

LANE = f"gate/{HEAD_A}"
STARTED = NOW - 180_000
RECONCILED = f"reconciled {HEAD_A} of {REPO}: no head event reached the lab"


def gate(actor: str = ACTOR, action: str = RECONCILE) -> HeadEvent:
    """Return the head event of a gate run on HEAD_A."""
    return HeadEvent(GATE, REPO, HEAD_A, BASE, actor, action, lane=LANE)


def graded_on_dev(lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch) -> Run:
    """Return a lab that graded HEAD_A as a push to dev, as it did every gate head before its gate."""
    run = lab({HEAD_A: plan({"lint": (unit(1),)})}, None)
    monkeypatch.setattr(run.lab.expander, "gate_base", lambda repo, head, named: named, raising=False)
    run.cache(unit(1))
    run.push(HEAD_A, lane="dev")
    run.tick(NOW - 1000)
    assert [grade.lane for grade in run.grades()] == ["dev"]
    return run


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_a_gate_head_the_lab_was_never_told_of_is_graded_as_a_gate_against_the_base_its_run_names(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch
) -> None:
    run = _restarted(graded_on_dev(lab, monkeypatch), FakeReader(running=[(STARTED, gate())]))
    actions = run.tick(NOW)
    assert actions[:2] == [RECONCILED, f"received {HEAD_A} on {LANE}"]
    [grade] = [grade for grade in run.grades() if grade.lane == LANE]
    assert (grade.head, grade.base, scheduler.CLASSES[grade.tier]) == (HEAD_A, BASE, "pull_request")


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
@pytest.mark.parametrize("waiting", [True, False], ids=["waiting", "graded"])
def test_a_gate_head_the_lab_was_told_of_is_left_alone(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, waiting: bool
) -> None:
    run = _restarted(graded_on_dev(lab, monkeypatch), None)
    if waiting:
        control.pause(run.lab.client, "pull_request", ())
    run.lab.inbox.pending.append(scheduler.Head(gate(action="completed"), LANE))
    run.tick(NOW)
    assert run.lab.client.hlen(scheduler.WAITING) == int(waiting)
    again = _restarted(run, FakeReader(running=[(STARTED, gate())]))
    assert RECONCILED not in again.tick(NOW + 1)


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
@pytest.mark.parametrize(("started", "taken"), [(STARTED, 1), (STARTED + 1, 0)])
def test_the_event_of_a_young_gate_run_gets_three_minutes_to_arrive(started: int, taken: int) -> None:
    reader = FakeReader(running=[(started, gate()), (started, gate())])
    found = reconciliation.gates(reader, NOW, frozenset({SLUG}), lambda repo, name: False)
    assert found == ([gate()] * taken, [])


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_a_refused_gate_head_is_taken_in_once(lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch) -> None:
    run = _restarted(graded_on_dev(lab, monkeypatch), FakeReader(running=[(STARTED, gate("a-stranger"))]))
    assert run.tick(NOW) == [RECONCILED, f"untrusted a-stranger head {HEAD_A}"]
    assert run.tick(NOW + reconciliation.CADENCE_MS) == []


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_a_failed_listing_of_the_gate_runs_is_named_and_hides_no_pull_request(lab: Callable[..., Run]) -> None:
    pulls = {SLUG: [_pull(HEAD_B, NOW - 1000)]}
    reader = FakeReader(pulls, {HEAD_B: NOW - 1000}, gates_failing=[OSError("github is down")])
    run = lab({HEAD_B: plan({"lint": (unit(1),)})}, reader, quiet_ms=500)
    actions = run.tick(NOW)
    assert actions[0] == f"cannot list the gate runs of {SLUG}: github is down"
    assert f"received {HEAD_B} on feature" in actions


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_a_gate_event_that_arrives_while_the_search_runs_wins() -> None:
    told: set[str] = set()

    def known(repo: str, name: str) -> bool:
        return name in told

    search = reconciliation.Reconciliation(beside=True)
    reader, served = FakeReader(running=[(STARTED, gate())]), frozenset({SLUG})
    assert search.run(reader, NOW, served, known) == ([], [])
    assert search.searching is not None
    assert search.searching.result(20) == ([gate()], [])
    told.add(LANE)
    assert search.run(reader, NOW, served, known) == ([], [])


@dataclass
class Runs:
    """GitHub's Actions API of one repository, which lists runs or raises."""

    listed: list[dict[str, Any]]
    error: Exception | None = None
    asked: list[str] = field(default_factory=list[str])

    def json(self, path: str) -> dict[str, Any]:
        self.asked.append(path)
        if self.error:
            raise self.error
        return {"workflow_runs": self.listed}

    def archive(self, path: str) -> bytes | None:
        raise AssertionError(path)


def listed(**changes: Any) -> dict[str, Any]:
    """Return a gate run as GitHub lists it."""
    return {
        "path": ".github/workflows/test.yml",
        "repository": {"html_url": REPO},
        "head_sha": HEAD_A,
        "display_title": f"Tests since {BASE}",
        "triggering_actor": {"login": ACTOR},
        "run_started_at": "2026-12-27T15:37:21Z",
        **changes,
    }


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_the_gate_runs_in_progress_are_read_with_one_request_as_their_events_would_name_them() -> None:
    picked = listed(head_sha=HEAD_B, display_title=f"Tests of {HEAD_A} since {BASE}")
    github = Runs([listed(), picked, listed(path=".github/workflows/proofs.yml")])
    found = open_pulls.OpenPulls(actions=lambda repo: github).gates(REPO)
    assert found == [(datetime(2026, 12, 27, 15, 37, 21, tzinfo=timezone.utc), gate())] * 2
    assert github.asked == ["actions/runs?branch=dev&event=workflow_dispatch&status=in_progress&per_page=100"]


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
def test_a_gate_run_is_searched_in_the_lane_its_delivered_event_is_held_in() -> None:
    [delivered] = scheduler.BusInbox(Consumer([recorded(REPO)])).heads()
    [(_, searched)] = open_pulls.OpenPulls(actions=lambda repo: Runs([listed()])).gates(REPO)
    assert delivered.event.head == searched.head
    assert delivered.lane == searched.lane == reconciliation.known_as(searched) == LANE


@pytest.mark.feature("lab-grades-a-gate-head-it-never-received")
@pytest.mark.parametrize(
    "github",
    [
        Runs([], FetchRefused("answered 403")),
        Runs([], FetchUnanswered("answered 502")),
        Runs([listed(triggering_actor=None)]),
        Runs([listed(run_started_at="yesterday")]),
    ],
    ids=["refused", "unanswered", "no-actor", "no-time"],
)
def test_gate_runs_that_cannot_be_read_raise_an_os_error(github: Runs) -> None:
    with pytest.raises(OSError, match=f"the gate runs of {SLUG} cannot be read"):
        open_pulls.OpenPulls(actions=lambda repo: github).gates(REPO)
