from typing import Any

import pytest

from scripts.feature_checks import changelog_at_home
from scripts.swarm import fresh_proof, lab_start_check, merge_queue
from scripts.swarm.store import SwarmError
from tests.test_dev_push_at_home_check import HOSTED, LIGHT, SKIPPED, Job, github

pytestmark = pytest.mark.unit


@pytest.mark.feature("release-changelog-model-call-at-home")
def test_the_check_is_registered() -> None:
    assert fresh_proof.CHECKS["changelog-jobs-at-home"] is changelog_at_home.holds


@pytest.mark.feature("release-changelog-model-call-at-home")
@pytest.mark.parametrize(
    ("jobs", "passes"),
    [([LIGHT, LIGHT], True), ([HOSTED, LIGHT], False), ([LIGHT, SKIPPED], True), ([SKIPPED], False)],
    ids=["home", "explain-hosted", "skipped-hosted", "none-ran"],
)
def test_it_passes_only_when_every_job_of_the_last_green_changelog_run_was_at_home(
    monkeypatch: pytest.MonkeyPatch, jobs: list[Job], passes: bool
) -> None:
    monkeypatch.setattr(merge_queue, "rest", github(jobs, workflow="changelog.yml"))
    assert changelog_at_home.holds() is passes


@pytest.mark.feature("release-changelog-model-call-at-home")
@pytest.mark.parametrize("fault", ["no-answer", "no-green-run"])
def test_it_cannot_tell_without_an_answer_about_the_changelog_run(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    def silent(_path: str, _run: Any) -> Any:
        raise SwarmError("GitHub API failed")

    answers = {"no-answer": silent, "no-green-run": github([LIGHT], runs=0, workflow="changelog.yml")}
    monkeypatch.setattr(merge_queue, "rest", answers[fault])
    with pytest.raises(lab_start_check.CannotTell, match="Changelog"):
        changelog_at_home.holds()
