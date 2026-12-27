"""The live check that the installed test planner follows no name for the last few tests left."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts import dep_manifest
from scripts.feature_checks import planner_stop
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_registered_check_sees_the_last_tests_run_with_no_name_followed() -> None:
    assert fresh_proof.CHECKS["planner-stop-few-left"] is planner_stop.holds
    assert planner_stop.holds()


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
@pytest.mark.parametrize("always", [True, False])
def test_the_registered_check_fails_once_names_are_followed_always_or_never(
    monkeypatch: pytest.MonkeyPatch, always: bool
) -> None:
    def plan(manifest: dict[str, Any], changed: list[Any], run: str, readers: Callable[[], set[str]]) -> dict[str, Any]:
        left = set(manifest["tests"]) - dep_manifest.invalidated(manifest, changed)[0]
        return {"tests": sorted(left - readers()) if always else []}

    monkeypatch.setattr(dep_manifest, "plan", plan)
    assert not planner_stop.holds()
