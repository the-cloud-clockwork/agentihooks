import os
import time
from pathlib import Path

import pytest

from scripts.swarm import controller, controller_probes, redis_grace
from scripts.swarm.store import Unreachable
from scripts.swarm_v2 import control_service

pytestmark = pytest.mark.unit


def _refused() -> None:
    raise Unreachable("Redis is unreachable (connection refused)")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.delenv(redis_grace.GRACE_ENV, raising=False)
    monkeypatch.delenv(controller_probes.PORT_ENV, raising=False)
    monkeypatch.setattr(controller, "connect", _refused)
    outage = redis_grace.marker(os.environ)
    outage.parent.mkdir(parents=True)
    outage.write_text(str(time.time() - 500))
    return tmp_path


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_the_live_command_passes_past_the_grace_window_for_as_long_as_the_start_waits(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert controller.main(["live"]) == 1
    with control_service.starting(os.environ):
        assert [controller.main(["live"]) for _ in range(3)] == [0, 0, 0]
        assert "live while the start waits" in capsys.readouterr().out
    assert controller.main(["live"]) == 1


def test_a_start_that_ended_in_its_wait_leaves_no_live_command_passing(home: Path) -> None:
    with pytest.raises(Unreachable), control_service.starting(os.environ):
        _refused()
    assert controller.main(["live"]) == 1
