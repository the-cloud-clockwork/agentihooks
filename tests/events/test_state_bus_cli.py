import stat
from pathlib import Path

import pytest

from scripts import cli_delegates, init_agent
from scripts.events import state, state_bus_cli

pytestmark = pytest.mark.unit


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_state_bus_set_writes_only_the_key_in_a_private_file(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli_delegates.delegated_cli(["state-bus", "set", "names,routing"]) is state_bus_cli.main
    assert state_bus_cli.main(["set", " routing , names "]) == 0

    written = home / state_bus_cli.FILE
    assert written.read_text() == f"{state.BUS_BUCKETS_ENV}=names,routing\n"
    assert stat.S_IMODE(written.stat().st_mode) == 0o600
    assert state_bus_cli.main(["set"]) == 0
    assert written.read_text() == f"{state.BUS_BUCKETS_ENV}=\n"
    capsys.readouterr()
    assert state_bus_cli.main(["show"]) == 0
    assert capsys.readouterr().out == f"{state.BUS_BUCKETS_ENV}=\n"


@pytest.mark.feature("fleet-state-buckets-root-kv")
@pytest.mark.parametrize(
    ("listed", "refusal"), [("routing,fencing", "cannot list fencing"), ("scheduler", "scheduler")]
)
def test_state_bus_set_refuses_pinned_and_unknown_buckets(
    home: Path, capsys: pytest.CaptureFixture[str], listed: str, refusal: str
) -> None:
    assert state_bus_cli.main(["set", listed]) == 2

    assert refusal in capsys.readouterr().err
    assert not (home / state_bus_cli.FILE).exists()


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_launched_swarm_seat_inherits_the_state_bus_buckets() -> None:
    environ = {"AGENTIHOOKS_SWARM": "rig", state.BUS_BUCKETS_ENV: "routing,names"}

    assert f"export {state.BUS_BUCKETS_ENV}=routing,names\n" in init_agent._swarm_exports(environ)
    assert state.BUS_BUCKETS_ENV not in init_agent._swarm_exports({"AGENTIHOOKS_SWARM": "rig"})
