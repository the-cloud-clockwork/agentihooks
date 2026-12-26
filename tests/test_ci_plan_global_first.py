"""The fresh session check of the test planner's early answer fails once the planner loses that answer."""

import pytest

from scripts import dep_manifest
from scripts.feature_checks import plan_global_first
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("test-plan-asks-global-changes-first")
def test_the_live_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["test-plan-global-first"] is plan_global_first.kept
    assert plan_global_first.kept()


@pytest.mark.feature("test-plan-asks-global-changes-first")
@pytest.mark.parametrize("answer", [None, "docs/a.md"], ids=["never-global", "always-global"])
def test_the_live_check_fails_once_the_planner_answers_the_same_for_every_change(
    monkeypatch: pytest.MonkeyPatch, answer: str | None
) -> None:
    monkeypatch.setattr(dep_manifest, "global_change", lambda *_: answer)
    assert not plan_global_first.kept()


@pytest.mark.feature("test-plan-asks-global-changes-first")
def test_the_live_check_fails_once_a_changed_conftest_asks_for_the_record(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dep_manifest, "_reruns_every_test", lambda _: False)
    assert not plan_global_first.kept()
