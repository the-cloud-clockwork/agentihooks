"""The fresh session check that a hive counts its agents past one unreadable agent list."""

from typing import Any

import pytest

from scripts.swarm import fresh_proof

CHECK = "hive-count-unreadable-list"
REPORT_CHECK = "hive-list-past-torn-report"


@pytest.mark.feature("hive-count-past-unreadable-list")
@pytest.mark.parametrize("fault", ["", "counts zero", "forgets the last list", "names no swarm"])
def test_the_check_needs_the_count_the_last_list_and_the_line(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    from scripts.swarm import agent_lists

    def nothing(*args: Any, **kwargs: Any) -> int:
        return 0

    if fault == "counts zero":
        monkeypatch.setattr(agent_lists, "unlisted", nothing)
    elif fault == "forgets the last list":
        monkeypatch.setattr(agent_lists, "_keep", nothing)
    elif fault == "names no swarm":
        monkeypatch.setattr(agent_lists, "print", nothing, raising=False)

    assert fresh_proof.CHECKS[CHECK]() is not bool(fault)


@pytest.mark.feature("hive-count-past-unreadable-list")
def test_the_check_ends_in_the_error_of_a_count_that_stops_on_the_torn_list(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import agent_lists

    monkeypatch.setattr(agent_lists, "BROKEN", ())

    with pytest.raises(ValueError):
        fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("hive-count-past-unreadable-report")
@pytest.mark.parametrize("fault", ["", "counts zero", "names no hive"])
def test_the_check_of_a_torn_process_report_needs_the_full_hive_and_the_line(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.swarm import agent_lists

    def nothing(*args: Any, **kwargs: Any) -> tuple[None, bool]:
        return None, True

    if fault == "counts zero":
        monkeypatch.setattr(agent_lists, "processes", nothing)
    elif fault == "names no hive":
        monkeypatch.setattr(agent_lists, "print", nothing, raising=False)

    assert fresh_proof.CHECKS[REPORT_CHECK]() is not bool(fault)


@pytest.mark.feature("hive-count-past-unreadable-report")
def test_the_check_ends_in_the_error_of_a_listing_that_stops_on_the_torn_process_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import agent_lists

    monkeypatch.setattr(agent_lists, "BROKEN", ())

    with pytest.raises(ValueError):
        fresh_proof.CHECKS[REPORT_CHECK]()
