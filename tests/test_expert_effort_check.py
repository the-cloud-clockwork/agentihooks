"""The fresh session check that a started expert runs at the effort its lineage asked for."""

from typing import Any

import pytest

from scripts import init_agent, select_profile
from scripts.feature_checks import expert_effort, expert_launch_pin
from scripts.swarm import effort_range, expert_launch, expert_lineage, fresh_proof, runtime

pytestmark = pytest.mark.unit


@pytest.mark.feature("expert-kind-and-launch-pin")
@pytest.mark.parametrize("live", [0, 1])
@pytest.mark.parametrize(
    "fault", ["", "start", "pin", "spawn", "launch", "report", "profile", "resume", "every lane at max"]
)
def test_the_effort_check_needs_every_step_to_keep_max_and_each_live_expert_on_its_lineage(
    monkeypatch: pytest.MonkeyPatch, fault: str, live: int
) -> None:
    def lowered(*_: Any) -> list[str]:
        return ["--model", "fable", "--effort", "xhigh"]

    pin = expert_launch.pin
    faults: dict[str, tuple[Any, str, Any]] = {
        "start": (expert_launch, "EFFORTS", ("xhigh",)),
        "pin": (expert_launch, "pin", lambda lane, picked, harness, _: pin(lane, picked, harness, "xhigh")),
        "spawn": (runtime, "_model_args", lowered),
        "launch": (effort_range, "launch_args", lowered),
        "report": (init_agent, "model_effort", lambda *_: ("fable", "xhigh")),
        "profile": (select_profile, "_effort", lambda *_: "xhigh"),
        "resume": (expert_lineage, "resumed", lambda store, slug, agent: agent),
        "every lane at max": (effort_range, "launch_args", lambda agent, args, environ: args),
    }
    if fault:
        monkeypatch.setattr(*faults[fault])
    monkeypatch.setattr(expert_launch_pin, "main", lambda: live)
    passes = not fault and not live
    assert expert_effort.kept() is passes
    assert fresh_proof._observe("expert-effort-kept") is passes
