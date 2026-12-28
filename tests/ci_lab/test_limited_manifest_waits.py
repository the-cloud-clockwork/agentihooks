"""A head whose test manifest GitHub refuses for a rate limit waits until the limit is over and is never refused for it,
while ten true failures still refuse it."""

import io
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from unittest.mock import Mock

import pytest
import requests

from scripts.ci_lab import scheduler
from scripts.ci_lab.intake import GradeRequest
from scripts.ci_lab.manifests import Actions, Fetcher, FetchLimited, FetchUnanswered
from scripts.feature_checks import lab_limited_manifest
from scripts.swarm import fresh_proof
from tests.ci_lab.test_limited_check_waits import LIMITS, START, Refusal, answer
from tests.ci_lab.test_manifests import GATE_RUNS_PATH
from tests.ci_lab.test_scheduler import (
    BASE,
    HEAD_A,
    HEAD_B,
    SLUG,
    STORED_MANIFEST,
    Run,
    packed_file,
    plan,
    unit,
)
from tests.ci_lab.test_scheduler import lab as _lab
from tests.ci_lab.test_scheduler_ask_ahead import _pull, _quiet

lab = _lab
CHECK = "lab-limited-manifest-waits"
QUIET_S = 30
AT_ONCE = Refusal(429, {"retry-after": "0"}, "", QUIET_S)
SERVER_ERROR = Refusal(502)


@dataclass
class GitHub:
    """GitHub's answers to a manifest search at a time the test moves, each refused while a refusal is set."""

    at: float = START
    refusal: Refusal | None = None
    asked: int = 0

    def get(self, url: str, **_: object) -> Mock:
        self.asked += 1
        if self.refusal is not None:
            return answer(200, {}, self.refusal)
        if url.endswith("/zip"):
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w") as written:
                written.writestr("packed.json", packed_file(STORED_MANIFEST, BASE))
            return Mock(status_code=200, content=archive.getvalue())
        source = {"id": 1, "head_sha": BASE, "head_branch": "dev", "repository_id": 1, "head_repository_id": 1}
        kept = [{"id": 2, "expired": False, "workflow_run": source}]
        return answer(200, {"workflow_runs": [], "artifacts": kept}, None)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setattr(requests, "get", fake.get)
    monkeypatch.setattr(time, "time", lambda: fake.at)
    return fake


def searching(lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch) -> Run:
    """Return a lab whose heads expand once the manifest of their base is found through GitHub."""
    run = lab({head: plan({"lint": (unit(1),)}) for head in (HEAD_A, HEAD_B)}, quiet_ms=QUIET_S * 1000)
    reader = Actions(SLUG, Mock(get_token=Mock(return_value="fixture")))
    stored = scheduler.StoredManifests(run.lab.objects, Fetcher(lambda _: reader).nearest)
    planned = run.lab.expander.expand

    def expand(request: GradeRequest) -> scheduler.Plan:
        assert stored(request.repo, [request.base]) is not None
        return planned(request)

    monkeypatch.setattr(run.lab.expander, "expand", expand)
    return run


def tick(run: Run, github: GitHub, second: float) -> list[str]:
    """Run one pass that many seconds after the start."""
    github.at = START + second
    return run.tick(int(github.at * 1000))


@pytest.mark.feature("lab-limited-manifest-waits")
@pytest.mark.parametrize("limit", [*LIMITS.values(), AT_ONCE], ids=[*LIMITS, "asked-again-at-once"])
@pytest.mark.parametrize("hotfix", [False, True], ids=["quiet-window", "no-quiet-window"])
def test_a_head_refused_its_manifest_for_a_limit_is_graded_after_it_and_nothing_asks_github_before(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, github: GitHub, hotfix: bool, limit: Refusal
) -> None:
    github.refusal = limit
    run = searching(lab, monkeypatch)
    if hotfix:
        run.lab.fixes.add(HEAD_A)
        run.push(HEAD_A, event="pull_request")
    else:
        run.push(HEAD_A)
        tick(run, github, -QUIET_S)
    until = time.strftime("%H:%M:%S UTC", time.gmtime(START + limit.wait_s))
    refused = f"GET {GATE_RUNS_PATH} answered {limit.status}"
    assert tick(run, github, 0)[-1] == f"holding {HEAD_A}: {refused}, asked again at {until}"
    for second in (*range(2, limit.wait_s - 1, 28), limit.wait_s - 1):
        assert tick(run, github, second) == []
    assert github.asked == 1
    github.refusal = None
    assert any(line.startswith("grading ") for line in tick(run, github, limit.wait_s))
    assert run.grade(HEAD_A).head == HEAD_A
    assert run.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-limited-manifest-waits")
def test_a_head_outlasts_more_limits_than_the_failures_that_refuse_it(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, github: GitHub
) -> None:
    github.refusal = LIMITS["secondary-limit"]
    run = searching(lab, monkeypatch)
    run.push(HEAD_A)
    tick(run, github, -QUIET_S)
    limits = 2 * scheduler.UNANSWERED_FETCHES
    for number in range(limits):
        assert tick(run, github, 60 * number)[-1].startswith(f"holding {HEAD_A}: ")
    assert github.asked == limits
    assert run.lab.poster.posts == []
    github.refusal = None
    tick(run, github, 60 * limits)
    assert run.grade(HEAD_A).head == HEAD_A


@pytest.mark.feature("lab-limited-manifest-waits")
def test_ten_true_failures_refuse_a_head_with_limits_between_them(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, github: GitHub
) -> None:
    run = searching(lab, monkeypatch)
    run.push(HEAD_A)
    tick(run, github, -QUIET_S)
    lines: list[str] = []
    for number in range(2 * scheduler.UNANSWERED_FETCHES):
        assert run.lab.client.hlen(scheduler.WAITING) == 1
        github.refusal = SERVER_ERROR if number % 2 else LIMITS["secondary-limit"]
        lines = tick(run, github, 60 * number)
    reason = f"10 fetches in a row got no answer or a server error, the last: GET {GATE_RUNS_PATH} answered 502"
    assert lines[-1] == f"cannot expand {HEAD_A}: {reason}"
    assert run.lab.client.hgetall(scheduler.WAITING) == {}


@pytest.mark.feature("lab-limited-manifest-waits")
def test_a_newer_head_of_the_lane_waits_for_the_same_limit_without_a_request(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, github: GitHub
) -> None:
    limit = github.refusal = LIMITS["allowance-used-up"]
    run = searching(lab, monkeypatch)
    run.push(HEAD_A)
    tick(run, github, -QUIET_S)
    tick(run, github, 0)
    run.push(HEAD_B)
    for second in range(30, limit.wait_s, 30):
        tick(run, github, second)
    assert github.asked == 1
    github.refusal = None
    tick(run, github, limit.wait_s)
    assert [grade.head for grade in run.grades()] == [HEAD_B]


@pytest.mark.feature("lab-limited-manifest-waits")
def test_nothing_is_asked_ahead_for_a_head_that_waits_for_a_limit(
    lab: Callable[..., Run], monkeypatch: pytest.MonkeyPatch, github: GitHub
) -> None:
    run, read, ahead = _quiet(lab)
    expand = Mock(side_effect=FetchLimited("limited", START + 2400))
    monkeypatch.setattr(run.lab.expander, "expand", expand)
    _pull(run, HEAD_A, 41)
    tick(run, github, 0)
    tick(run, github, 1)
    asked = (expand.call_count, read.call_count, ahead.call_count)
    assert expand.call_count == 1
    for second in range(2, 2400, 60):
        assert tick(run, github, second) == []
    assert (expand.call_count, read.call_count, ahead.call_count) == asked


@pytest.mark.feature("lab-limited-manifest-waits")
def test_the_registered_check_passes_on_the_installed_lab() -> None:
    assert fresh_proof.CHECKS[CHECK] is lab_limited_manifest.waits
    assert lab_limited_manifest.waits() is True


@pytest.mark.feature("lab-limited-manifest-waits")
@pytest.mark.parametrize(
    "refused",
    [lambda said, _: FetchUnanswered(said), lambda said, until: FetchLimited(said, until - 7200)],
    ids=["limit-counted", "limit-not-awaited"],
)
def test_the_registered_check_fails_when_a_limit_is_counted_or_not_awaited(
    monkeypatch: pytest.MonkeyPatch, refused: Callable[[str, float], Exception]
) -> None:
    monkeypatch.setattr("scripts.ci_lab.manifests.FetchLimited", refused)
    assert lab_limited_manifest.waits() is False
