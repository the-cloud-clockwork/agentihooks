"""The fresh session check of the lane pick answers no on a page whose task row loses the pick or its behaviour."""

import subprocess

import pytest

from scripts.feature_checks import swarm_lane_row_pick
from scripts.swarm import fresh_proof, lab_start_check

pytestmark = pytest.mark.unit


def scripts() -> list[str]:
    return [(swarm_lane_row_pick.MODULES / name).read_text(encoding="utf-8") for name in ("render.js", "state.js")]


@pytest.mark.feature("swarm-lane-row-pick")
def test_the_registered_check_passes_on_the_installed_page() -> None:
    assert fresh_proof.CHECKS["swarm-lane-row-pick"] is swarm_lane_row_pick.picked
    assert swarm_lane_row_pick.picked() is True


@pytest.mark.feature("swarm-lane-row-pick")
@pytest.mark.parametrize(
    ("kept", "broken"),
    [
        ("rankPick(key, item), lanePick(key, item)", "rankPick(key, item)"),
        ('|| item.state === "done" ? "" : false, on: { change: () => queue({ op: "swarm_lane_set"', None),
        ("lane: Number(pick.value)", "lane: pick.value"),
        ("(phases.find((p) => p.id === item.phase) || {}).swarm_lane || 1", "1"),
        ('sending && sending.op === "swarm_lane_set" ? sending.lane : swarmLane', "swarmLane"),
        ("function lanePick(key, item) {", "function lanePick(key, item) { throw 1;"),
    ],
    ids=["no pick", "done task open", "lane as text", "phase forgotten", "sent lane not shown", "does not run"],
)
def test_the_check_fails_once_the_pick_breaks(kept: str, broken: str | None) -> None:
    render, state = scripts()
    assert (render + state).count(kept) == 1
    text = kept.replace('|| item.state === "done" ', "") if broken is None else broken
    assert swarm_lane_row_pick.shown(render.replace(kept, text), state.replace(kept, text)) != swarm_lane_row_pick.SHOWN


@pytest.mark.feature("swarm-lane-row-pick")
def test_a_machine_that_cannot_run_the_page_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*_: object, **__: object) -> None:
        raise subprocess.TimeoutExpired("node", swarm_lane_row_pick.WITHIN_S)

    with monkeypatch.context() as patch:
        patch.setattr(subprocess, "run", slow)
        with pytest.raises(lab_start_check.CannotTell, match="no answer: TimeoutExpired"):
            swarm_lane_row_pick.picked()
    monkeypatch.setenv("PATH", "")
    with pytest.raises(lab_start_check.CannotTell, match="no node"):
        swarm_lane_row_pick.picked()
