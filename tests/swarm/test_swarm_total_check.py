"""The fresh session check that a manual swarm keeps its lane limits inside its max agents."""

from typing import Any

import pytest

from scripts.feature_checks import swarm_total
from scripts.swarm import autoscale, fresh_proof

CHECK = "swarm-total-in-manual-scaling"


@pytest.mark.feature("swarm-total-fresh-check")
def test_the_check_is_registered_and_holds_on_this_code() -> None:
    assert fresh_proof.CHECKS[CHECK] is swarm_total.holds
    assert swarm_total.holds() is True


@pytest.mark.feature("swarm-total-fresh-check")
@pytest.mark.parametrize("cut", ["never", "always"])
def test_the_check_fails_when_the_limits_are_not_cut_or_a_swarm_with_no_total_is(
    monkeypatch: pytest.MonkeyPatch, cut: str
) -> None:
    trimmed = autoscale.trimmed

    def broken(caps: Any, live: Any, demand: Any, total: int) -> dict[str, int]:
        return dict(caps) if cut == "never" else trimmed(caps, live, demand, total or 50)

    monkeypatch.setattr(autoscale, "trimmed", broken)
    assert swarm_total.holds() is False
