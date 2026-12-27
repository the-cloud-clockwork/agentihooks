from typing import Any

import pytest

from scripts import init_agent
from scripts.feature_checks import master_start_keeps_five_minutes
from scripts.feature_checks.registered import master_start_keeps_five_minutes as registration
from scripts.swarm import fresh_proof, naming, runtime

NAME = "master-start-keeps-five-minutes"


@pytest.mark.feature("stored-login-launch-deadline")
def test_installed_launch_deadline_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS[NAME] is registration.check is master_start_keeps_five_minutes.holds
    assert fresh_proof.CHECKS[NAME]()


@pytest.mark.feature("stored-login-launch-deadline")
@pytest.mark.parametrize("outer", [False, True])
def test_installed_launch_deadline_check_rejects_an_extended_deadline(
    monkeypatch: pytest.MonkeyPatch, outer: bool
) -> None:
    module, field = (runtime, "SPAWN_TIMEOUT_S") if outer else (init_agent, "LAUNCH_DEADLINE_S")
    monkeypatch.setattr(module, field, 600)
    assert not fresh_proof.CHECKS[NAME]()


@pytest.mark.feature("stored-login-launch-deadline")
@pytest.mark.parametrize("lane,agent", [("master", "claude"), ("slave", "claude"), ("master", "codex")])
def test_installed_launch_deadline_check_rejects_a_changed_route_timeout(
    monkeypatch: pytest.MonkeyPatch, lane: str, agent: str
) -> None:
    original = runtime.HerdrRuntime._argv

    def changed(
        self: runtime.HerdrRuntime, config: Any, name: str, harness: str, *args: Any, **kwargs: Any
    ) -> list[str]:
        argv = original(self, config, name, harness, *args, **kwargs)
        if naming.lane_of(name) == lane and harness == agent:
            argv[argv.index("--route-timeout") + 1] = "390"
        return argv

    monkeypatch.setattr(runtime.HerdrRuntime, "_argv", changed)
    assert not fresh_proof.CHECKS[NAME]()
