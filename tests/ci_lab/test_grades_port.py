"""The scheduler's metrics port answers the grades of a commit as the lease port does, no lease call, and no secret."""

import json
import urllib.error
import urllib.request
from collections.abc import Callable

import pytest

from scripts.ci_lab import lease_api, metrics, scheduler
from tests.ci_lab.test_scheduler import HEAD_A, HEAD_B, Run, _read
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler_snapshot import _listening, _started

lab = _lab
TOKEN = "gh" + "p_" + "a" * 36
LEASE_ROUTES = [*lease_api.ROUTES, lease_api.BUNDLE_ROUTE]


def _asked(method: str, url: str) -> tuple[int, object]:
    request = urllib.request.Request(url, data=b"{}" if method == "POST" else None, method=method)
    try:
        with urllib.request.urlopen(request, timeout=5) as reply:
            return reply.status, json.loads(reply.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_the_metrics_port_answers_the_grades_the_lease_port_answers(lab: Callable[..., Run]) -> None:
    run = _started(lab)
    with _listening(run, [1000]) as (api, exposition):
        base = exposition.removesuffix("/metrics")
        graded = _asked("GET", f"{base}/grades/{HEAD_A}")
        assert graded == (200, json.loads(_read(f"{api}/grades/{HEAD_A}")))
        assert graded == (200, {"head": HEAD_A, "grades": [scheduler.summary(run.grade(HEAD_A), run.lab.objects)]})
        assert _asked("GET", f"{base}/grades/{HEAD_B}") == (200, {"head": HEAD_B, "grades": []})
        refused = {"error": "a grade lookup names one full commit sha"}
        assert _asked("GET", f"{base}/grades/{HEAD_A[:39]}") == (400, refused)


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_the_metrics_port_answers_no_lease_call_and_takes_no_post_for_a_grade(lab: Callable[..., Run]) -> None:
    run = _started(lab)
    with _listening(run, [1000]) as (_, exposition):
        base = exposition.removesuffix("/metrics")
        calls = [*LEASE_ROUTES, ("POST", f"/grades/{HEAD_A}")]
        assert {_asked(method, f"{base}{path}")[0] for method, path in calls} == {404}
    assert run.lab.client.smembers(scheduler.LIVE) == {run.grade(HEAD_A).run}


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_a_metrics_port_given_no_grades_answers_none() -> None:
    answered = metrics.respond(lambda: None, metrics.Registry(), "GET", f"/grades/{HEAD_A}")
    assert (answered[0], json.loads(answered[2])) == (404, {"error": "not found"})


@pytest.mark.feature("lab-grades-on-metrics-port")
def test_a_grade_shows_its_error_and_refusal_text_without_secrets(lab: Callable[..., Run]) -> None:
    grade = _started(lab).grade(HEAD_A)
    grade.error = f"ValueError: cannot read {TOKEN}"
    grade.refused_checks = {"lint": {"conclusion": "failure", "reason": f"answered 422: {TOKEN}"}}
    shown = scheduler.summary(grade)
    assert shown["error"] == "ValueError: cannot read [REDACTED:github_token]"
    assert shown["refused_checks"] == {
        "lint": {"conclusion": "failure", "reason": "answered 422: [REDACTED:github_token]"}
    }
    assert TOKEN not in json.dumps(shown)
