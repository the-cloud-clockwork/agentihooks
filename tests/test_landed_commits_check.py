"""The fresh session check that the landed mode counts every commit of a stand in for GitHub once."""

from typing import Any

import pytest

from scripts.ci_metrics import landed, report
from scripts.feature_checks import landed_commits
from scripts.swarm import fresh_proof

CHECK = "landed-commits-counted"


@pytest.mark.feature("landed-commits-counted")
def test_the_check_passes_on_the_mode_as_it_is() -> None:
    assert fresh_proof.CHECKS[CHECK] is landed_commits.counted
    assert landed_commits.counted() is True


@pytest.mark.feature("landed-commits-counted")
@pytest.mark.parametrize("fault", ["last-page-lost", "no-default-branch", "numbers-lost", "one-id-for-all"])
def test_the_check_refuses_a_mode_whose_counts_are_wrong(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    assert CHECK in fresh_proof.CHECKS
    history, row = landed.history, report.landed_row

    def first_page(*asked: Any) -> list[dict[str, Any]] | None:
        found = history(*asked)
        return found and found[:100]

    def only_dev(repo: str, branch: str, *asked: Any) -> list[dict[str, Any]] | None:
        return history(repo, branch, *asked) if branch == landed.INTEGRATION else None

    def same_id(*given: Any) -> dict[str, Any]:
        return {**row(*given), "event_id": "ci-landed"}

    faults: dict[str, tuple[Any, str, Any]] = {
        "last-page-lost": (landed, "history", first_page),
        "no-default-branch": (landed, "history", only_dev),
        "numbers-lost": (landed, "squash_number", lambda commit: 0),
        "one-id-for-all": (report, "landed_row", same_id),
    }
    monkeypatch.setattr(*faults[fault])
    assert fresh_proof.CHECKS[CHECK]() is False
