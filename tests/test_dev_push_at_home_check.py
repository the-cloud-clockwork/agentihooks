from collections.abc import Callable
from typing import Any

import pytest

from scripts.feature_checks import dev_push_at_home
from scripts.swarm import fresh_proof, lab_start_check, merge_queue
from scripts.swarm.store import SwarmError

pytestmark = pytest.mark.unit

HOME = {"conclusion": "success", "labels": ["anton-oss"]}
LIGHT = {"conclusion": "success", "labels": ["anton-oss-light"]}
HOSTED = {"conclusion": "success", "labels": ["ubuntu-latest"]}
SKIPPED = {"conclusion": "skipped", "labels": ["ubuntu-latest"]}
Job = dict[str, Any]
ASKED = {"dev-push.yml": ("branch=dev", "event=push", "status=success"), "changelog.yml": ("status=success",)}
RUN = {"dev-push.yml": 7, "changelog.yml": 9}


def github(
    jobs: list[Job], total: int | None = None, runs: int = 1, workflow: str = "dev-push.yml"
) -> Callable[[str, Any], Any]:
    """GitHub's answers about the last green run of a workflow, whose jobs come in pages of the size asked."""
    run = RUN[workflow]

    def rest(path: str, _run: Any) -> Any:
        if f"/workflows/{workflow}/runs?" in path:
            assert all(term in path for term in ASKED[workflow])
            return {"workflow_runs": [{"id": run}] * runs}
        assert f"/actions/runs/{run}/jobs?" in path
        asked = dict(pair.split("=") for pair in path.partition("?")[2].split("&"))
        size, page = int(asked["per_page"]), int(asked["page"])
        found = jobs[size * (page - 1) : size * page]
        return {"total_count": len(jobs) if total is None else total, "jobs": found}

    return rest


@pytest.mark.feature("dev-push-jobs-at-home")
def test_the_check_is_registered() -> None:
    assert fresh_proof.CHECKS["dev-push-jobs-at-home"] is dev_push_at_home.holds


@pytest.mark.feature("dev-push-jobs-at-home")
@pytest.mark.parametrize(
    ("jobs", "passes"),
    [
        ([HOME, LIGHT], True),
        ([HOME, SKIPPED], True),
        ([HOME] * 416 + [LIGHT], True),
        ([HOME] * 416 + [HOSTED], False),
        ([HOSTED, HOME], False),
        ([HOME, {"conclusion": "success", "labels": []}], False),
        ([SKIPPED], False),
        ([], False),
    ],
    ids=["home", "skipped-hosted", "many-pages", "hosted-on-last-page", "hosted", "no-label", "none-ran", "empty"],
)
def test_it_passes_only_when_every_job_that_ran_was_at_home(
    monkeypatch: pytest.MonkeyPatch, jobs: list[Job], passes: bool
) -> None:
    monkeypatch.setattr(merge_queue, "rest", github(jobs))
    assert dev_push_at_home.holds() is passes


@pytest.mark.feature("dev-push-jobs-at-home")
@pytest.mark.parametrize("fault", ["no-answer", "odd-answer", "no-green-run", "short-page"])
def test_it_cannot_tell_without_a_whole_reading(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    def silent(_path: str, _run: Any) -> Any:
        raise SwarmError("GitHub API failed")

    answers = {
        "no-answer": silent,
        "odd-answer": lambda _path, _run: {},
        "no-green-run": github([HOME], runs=0),
        "short-page": github([HOME], total=2),
    }
    monkeypatch.setattr(merge_queue, "rest", answers[fault])
    with pytest.raises(lab_start_check.CannotTell):
        dev_push_at_home.holds()
