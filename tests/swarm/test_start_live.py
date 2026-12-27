import os
import time
from pathlib import Path
from types import SimpleNamespace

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


def test_a_waits_file_a_killed_start_left_is_gone_once_the_next_start_has_waited(home: Path) -> None:
    left = redis_grace.marker(os.environ, redis_grace.START)
    left.touch()
    with control_service.starting(os.environ):
        assert controller.main(["live"]) == 0
    assert (left.exists(), controller.main(["live"])) == (False, 1)


def test_a_start_that_cannot_make_its_waits_file_closes_the_servers_it_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.write_text("")
    server, closed = SimpleNamespace(serve_forever=lambda: None), list[object]()
    monkeypatch.setattr(control_service, "serve", lambda *args: server)
    monkeypatch.setattr(control_service, "close", closed.extend)
    environ = {control_service.PORT_ENV: "8080", "AGENTIHOOKS_HOME": str(home)}
    with pytest.raises(NotADirectoryError) as raised, control_service.starting(environ):
        pytest.fail("the block ran")
    assert Path(raised.value.filename).name == "controller"
    assert closed == [server]
