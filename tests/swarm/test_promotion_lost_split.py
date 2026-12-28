from typing import Any

import pytest

from scripts.swarm import promotion_watch as watch


def jobs(causes: list[tuple[str, str]]) -> dict[str, dict[str, Any]]:
    return {name: {"name": name, "steps": []} for name, _ in causes}


@pytest.mark.feature("promotion-lost-split")
def test_recorded_lost_split_run_has_one_outage_cause() -> None:
    causes = [
        ("split (3.12)", "The runner lost communication with the server"),
        *[
            (
                f"unit (3.12, {shard})",
                "Download the durations this run splits on; Artifact not found for name: split-3.12",
            )
            for shard in range(1, 21)
        ],
        ("dep-manifest", "Artifact not found for name: collected-3.12"),
        ("shard-check (3.12)", "Artifact not found for name: collected-3.12"),
    ]

    found = watch.outages(causes, jobs(causes), {})

    assert [name for name, _ in found] == [watch.OUTAGE]
    assert "split (3.12) failed on CI infrastructure" in found[0][1]
    assert all(name in found[0][1] for name, _ in causes)


@pytest.mark.feature("promotion-lost-split")
@pytest.mark.parametrize("read", [{}, {"unit (3.12, 4)": {"tests/test_sample.py::test_real"}}])
def test_real_test_failure_beside_lost_split_keeps_its_cause(read: dict[str, set[str] | None]) -> None:
    failed = ("unit (3.12, 4)", "Run tests; AssertionError: expected 2, got 1")
    causes = [("split (3.12)", "The runner lost communication with the server"), failed]

    found = watch.outages(causes, jobs(causes), read)

    assert [name for name, _ in found] == [watch.OUTAGE, failed[0]]
    assert found[1] == failed


@pytest.mark.feature("promotion-lost-split")
@pytest.mark.parametrize("artifact", ["split-3.12", "collected-3.12"])
def test_missing_split_artifact_without_lost_split_keeps_its_cause(artifact: str) -> None:
    causes = [("unit (3.12, 4)", f"Artifact not found for name: {artifact}")]
    named = {**jobs(causes), "split (3.12)": {"name": "split (3.12)", "conclusion": "success"}}

    assert watch.outages(causes, named, {}) == causes


@pytest.mark.feature("promotion-lost-split")
@pytest.mark.parametrize(
    "message",
    [
        "Run tests; AssertionError: split-3.12 differs",
        "Artifact not found for name: coverage-3.12",
    ],
)
def test_lost_split_does_not_hide_failures_without_its_missing_artifact(message: str) -> None:
    failed = ("unit (3.12, 4)", message)
    causes = [("split (3.12)", "The runner lost communication with the server"), failed]

    assert watch.outages(causes, jobs(causes), {})[1:] == [failed]


@pytest.mark.feature("promotion-lost-split")
def test_lost_unit_shard_still_starves_its_consumers() -> None:
    causes = [
        ("unit (3.12, 4)", "The runner lost communication with the server"),
        ("sonar", "Missing coverage for shard 4"),
    ]

    assert [name for name, _ in watch.outages(causes, jobs(causes), {})] == [watch.OUTAGE]


@pytest.mark.feature("promotion-lost-split")
@pytest.mark.parametrize("fault", ["unfolded followers", "one code cause"])
def test_fresh_check_rejects_lost_split_followers_and_a_nonoutage(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks.registered.promotion_lost_split import check
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["promotion-lost-split"] is check
    assert check()

    def broken(
        causes: list[tuple[str, str]], named: dict[str, dict[str, Any]], read: dict[str, set[str] | None]
    ) -> list[tuple[str, str]]:
        return causes if fault == "unfolded followers" else [("unit (3.12, 4)", "Run tests failed")]

    monkeypatch.setattr(watch, "outages", broken)
    assert not check()
