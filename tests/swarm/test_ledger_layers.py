import json
from typing import Any

import pytest

from scripts.swarm import cli, ledger_layers
from scripts.swarm.store import AgentRecord
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_master_clearance import ENGINEER, MASTER, PLANNER, STRANGER, acting
from tests.swarm.test_master_clearance import swarm as swarm

pytestmark = pytest.mark.unit

SLAVE = "slave@a1b2c3-0001"


@pytest.fixture
def checks(swarm: Any) -> dict[str, bool]:
    _, ledger = swarm
    found: dict[str, bool] = {}
    ledger.set_active = found.__setitem__
    ledger.active = lambda slug: found.get(slug, False)
    return found


def printed(capsys: pytest.CaptureFixture[str]) -> list[Any]:
    return [json.loads(line) for line in capsys.readouterr().out.splitlines() if line.startswith("{")]


@pytest.mark.feature("ledger-active-check-authority")
@pytest.mark.parametrize("name", [MASTER, STRANGER])
def test_a_master_sets_and_clears_the_active_check_and_the_ledger_records_it(
    swarm: Any,
    checks: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    _, ledger = swarm
    acting(monkeypatch, name, "demo" if name == MASTER else "other")
    assert cli.main(["demo", "set", "active=on"]) == 0
    assert checks == {"demo": True}
    assert printed(capsys)[0] == {"swarm": "demo", "active": True}
    assert cli.main(["demo", "set", "active=off", "max-eng-agents=5"]) == 0
    assert checks == {"demo": False}
    assert swarm[0].config("demo").max_eng == 5
    shown = name.replace("@", " ").replace("-", " ")
    assert ledger.notes == [
        f"{shown} changed active from off to on.",
        f"{shown} changed active from on to off, max eng agents from 2 to 5.",
    ]


@pytest.mark.feature("ledger-active-check-authority")
def test_the_operator_sets_the_active_check(
    swarm: Any, checks: dict[str, bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    acting(monkeypatch, "", "")
    assert cli.main(["demo", "set", "active=on"]) == 0
    assert checks == {"demo": True}


@pytest.mark.feature("ledger-active-check-authority")
@pytest.mark.parametrize("name", [ENGINEER, PLANNER, SLAVE])
def test_no_other_lane_sets_the_active_check(
    swarm: Any,
    checks: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    store, _ = swarm
    store.put_agent("demo", AgentRecord(SLAVE, "slave", "", seat="slave@demo", state="working"))
    acting(monkeypatch, name, "demo")
    assert cli.main(["demo", "set", "active=on", "max-eng-agents=5"]) == 1
    assert checks == {}
    assert store.config("demo").max_eng == 2
    assert "active check" in capsys.readouterr().err or name != SLAVE


@pytest.mark.parametrize("value", ["", "yes", "true"])
def test_the_active_check_is_on_or_off(
    swarm: Any,
    checks: dict[str, bool],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    acting(monkeypatch, "", "")
    assert cli.main(["demo", "set", f"active={value}"]) == 1
    assert capsys.readouterr().err == "swarm: active takes on or off\n"
    assert checks == {}


def test_hive_placement_still_takes_on_or_off(
    swarm: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    acting(monkeypatch, "", "")
    assert cli.main(["demo", "set", "hive-placement=on"]) == 0
    assert swarm[0].config("demo").hive_placement is True
    capsys.readouterr()
    assert cli.main(["demo", "set", "hive-placement=maybe"]) == 1
    assert capsys.readouterr().err == "swarm: hive-placement takes on or off\n"


@pytest.mark.feature("ledger-active-check-authority")
@pytest.mark.parametrize("flags", [[], ["--active"]])
def test_a_swarm_gets_the_active_check_at_creation_only_when_asked(env: Any, flags: list[str]) -> None:  # noqa: F811
    _, ledger, _ = env
    found: dict[str, bool] = {}
    ledger.set_active = found.__setitem__
    assert run("fresh", "create", "--repo", "/repo", *flags) == 0
    assert found == ({"fresh": True} if flags else {})


def test_reading_the_check_names_on_and_off(swarm: Any, checks: dict[str, bool]) -> None:
    checks["demo"] = True
    assert [ledger_layers.reading(swarm[1], slug) for slug in ("demo", "other")] == ["on", "off"]


def test_a_swarm_without_a_record_is_not_running_off_home(swarm: Any) -> None:
    store, ledger = swarm
    ledger.binned = lambda slug: True
    assert [ledger_layers.running_off_home(store, ledger, slug) for slug in ("demo", "no-such")] == [True, False]
