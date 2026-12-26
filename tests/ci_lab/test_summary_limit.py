"""A completed check run of a grade that lost more units than GitHub's summary limit can name still reaches GitHub."""

from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest
import requests

from scripts.ci_lab import checks, outcomes, scheduler
from scripts.ci_lab.objects import S3Objects
from scripts.ci_lab.retry import Policy
from tests.ci_lab.test_scheduler import ACTOR, HEAD_A, SLUG, FixtureToken, Run, key, pull_plan, unit
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_store import BUCKET, Bucket

pytestmark = pytest.mark.timeout(180)
lab = _lab
UNITS = 1000
LIMIT = 65535


def limited(bodies: list[dict[str, Any]]) -> Callable[..., Mock]:
    """Return a GitHub that answers 422 to a check run whose summary or text is over its limit and keeps the rest."""

    def request(method: str, url: str, *, json: dict[str, Any], **_: Any) -> Mock:
        if any(len(json["output"][part]) > LIMIT for part in ("summary", "text")):
            return Mock(status_code=422, headers={}, text=f"Only {LIMIT} characters are allowed")
        bodies.append(json)
        run = len(bodies) if method == "POST" else int(url.rsplit("/", 1)[1])
        return Mock(status_code=201 if method == "POST" else 200, headers={}, json=Mock(return_value={"id": run}))

    return request


@pytest.mark.feature("lab-check-summary-limit")
@pytest.mark.parametrize(
    ("outcome", "conclusion"), [(outcomes.CANNOT_RUN, "neutral"), (outcomes.MISSING_MANIFEST, "failure")]
)
def test_github_accepts_the_completed_check_runs_of_a_grade_with_a_thousand_units_and_no_verdict(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, outcome: str, conclusion: str
) -> None:
    bodies: list[dict[str, Any]] = []
    monkeypatch.setattr(requests, "request", limited(bodies))
    opened = lab({HEAD_A: pull_plan({"lint": tuple(unit(number) for number in range(UNITS))})})
    objects = S3Objects(Bucket(), BUCKET, "ci/")
    poster = checks.Checks(SLUG, FixtureToken())
    ports = scheduler.Ports(
        opened.lab.inbox, opened.lab.expander, lambda _: poster, opened.lab.hotfixes, opened.lab.kube
    )
    settings = scheduler.Settings(frozenset({ACTOR}), 0, Policy(lost=0, failed=0))
    run = Run(opened.lab, scheduler.Scheduler(opened.lab.client, objects, ports, settings))
    run.push(HEAD_A, event="pull_request", action="synchronize")
    run.tick(1000)
    while grants := run.lease(slots=UNITS, ttl_ms=600_000):
        for grant in grants:
            run.finish(grant, outcome)

    actions = run.tick(1100)

    assert [action for action in actions if action.startswith("held ")] == []
    assert f"completed {run.grade(HEAD_A).run} {conclusion}" in actions
    completed = [body for body in bodies if body["status"] == "completed" and body["conclusion"] == conclusion]
    assert completed
    for body in completed:
        assert f"{UNITS} units " in body["output"]["summary"]
        assert f"{key('static', 0)}, " in body["output"]["summary"]
        assert f" and {UNITS - outcomes.KEYS_NAMED} more. " in body["output"]["summary"]


def shown(summary: str) -> checks.Output:
    """Return an output of no units with the summary."""
    return checks.Output("title", summary, (), "run-7", "b" * 40, "https://lab.example/grades/run-7")


@pytest.mark.feature("lab-check-summary-limit")
@pytest.mark.parametrize("letter", ["a", "\u2500", '"'])
@pytest.mark.parametrize("budget", [checks.CHECK_RUN_BUDGET, checks.DISPATCH_BUDGET])
def test_a_rendered_summary_over_its_budget_is_cut_with_a_note_and_keeps_the_grade_s_facts(
    budget: checks.Budget, letter: str
) -> None:
    facts = checks.render(shown(""))["summary"]
    room = (budget.summary - budget.size(facts)) // budget.size(letter)
    whole = checks.render(shown(letter * room), budget)["summary"]
    assert whole == letter * room + facts
    cut = checks.render(shown(letter * (LIMIT + 1)), budget)["summary"]
    assert budget.summary - budget.size(letter) < budget.size(cut) <= budget.summary <= LIMIT
    assert cut.startswith(letter * 1000)
    assert cut.endswith(checks.SUMMARY_CUT + facts)


@pytest.mark.feature("lab-check-summary-limit")
@pytest.mark.parametrize(("extra", "tail"), [(0, ""), (1, " and 1 more")])
def test_a_check_summary_names_unit_keys_up_to_its_cap_and_counts_the_rest(extra: int, tail: str) -> None:
    keys = [f"key-{number}" for number in range(outcomes.KEYS_NAMED + extra)]
    assert outcomes.key_list(keys) == ", ".join(keys[: outcomes.KEYS_NAMED]) + tail
