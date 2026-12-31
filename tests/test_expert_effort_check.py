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
def test_the_effort_check_needs_every_step_to_keep_the_requested_effort_and_each_live_expert_on_its_lineage(
    monkeypatch: pytest.MonkeyPatch, fault: str, live: int
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_EFFORT_MAX", "xhigh")
    effort = "high"

    def changed(call: Any) -> Any:
        def result(*args: Any, **kwargs: Any) -> Any:
            found = call(*args, **kwargs)
            return [*found[:-1], "xhigh"] if found[-1] == effort else found

        return result

    pin, resumed = expert_launch.pin, expert_lineage.resumed
    faults: dict[str, tuple[Any, str, Any]] = {
        "start": (expert_launch, "EFFORTS", tuple(value for value in expert_launch.EFFORTS if value != effort)),
        "pin": (
            expert_launch,
            "pin",
            lambda lane, picked, harness, asked: pin(lane, picked, harness, "xhigh" if asked == effort else asked),
        ),
        "spawn": (runtime, "_model_args", changed(runtime._model_args)),
        "launch": (effort_range, "launch_args", changed(effort_range.launch_args)),
        "report": (init_agent, "model_effort", changed(init_agent.model_effort)),
        "profile": (
            select_profile,
            "_effort",
            lambda harness, asked, lane: "xhigh" if asked == effort else asked,
        ),
        "resume": (
            expert_lineage,
            "resumed",
            lambda store, slug, agent: (
                agent if resumed(store, slug, agent).effort == effort else resumed(store, slug, agent)
            ),
        ),
        "every lane at max": (effort_range, "launch_args", lambda agent, args, environ: args),
    }
    if fault:
        monkeypatch.setattr(*faults[fault])
    monkeypatch.setattr(expert_launch_pin, "main", lambda: live)
    passes = not fault and not live
    assert expert_effort.kept() is passes
    assert fresh_proof._observe("expert-effort-kept") is passes


@pytest.mark.feature("expert-kind-and-launch-pin")
@pytest.mark.parametrize(("live", "passes"), [(0, True), (1, False)])
def test_a_requested_max_is_coerced_to_xhigh_through_every_step(
    monkeypatch: pytest.MonkeyPatch, live: int, passes: bool
) -> None:
    monkeypatch.setattr(expert_launch_pin, "main", lambda: live)
    assert expert_effort.kept() is passes


@pytest.mark.feature("expert-kind-and-launch-pin")
def test_a_step_that_lets_an_experts_max_through_breaks_the_coercion_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(effort_range, "launch_args", lambda agent, args, environ: args)
    monkeypatch.setattr(expert_launch_pin, "main", lambda: 0)
    assert expert_effort.kept() is False
