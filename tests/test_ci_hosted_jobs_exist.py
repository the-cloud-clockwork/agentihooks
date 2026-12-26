"""The list of jobs that stay on a hosted machine names no job of a deleted workflow."""

import json
from pathlib import Path

import pytest

from scripts import ci_runner_classes
from scripts.feature_checks import hosted_jobs_exist, pages_from_home
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
DELETED = "release.yml/release"


@pytest.mark.feature("hosted-jobs-still-exist")
def test_the_live_check_is_registered_and_fails_once_the_list_names_a_deleted_workflow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = fresh_proof.CHECKS["hosted-jobs-still-exist"]
    assert check()
    monkeypatch.setattr(ci_runner_classes, "PINNED_HOSTED", ci_runner_classes.PINNED_HOSTED | {DELETED})
    assert hosted_jobs_exist.gone() == [DELETED]
    assert not check()


@pytest.mark.feature("hosted-jobs-still-exist")
def test_a_package_without_the_table_is_judged_by_the_one_on_dev(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[str] = []
    table = dict.fromkeys(ci_runner_classes.PINNED_HOSTED, "hosted")

    def read(url: str) -> str:
        asked.append(url)
        return json.dumps(table)

    monkeypatch.setattr(pages_from_home, "read", read)
    assert hosted_jobs_exist.kept(tmp_path)
    lost, _ = table.popitem()
    assert hosted_jobs_exist.gone(tmp_path) == [lost]
    assert asked == [pages_from_home.CLASSES] * 2
