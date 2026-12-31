"""``agentihooks brain`` asks the installed brain connector, whether the home names it or not."""

import argparse
from typing import Any

import pytest

from hooks.connectors.contract import Block, Event
from scripts import brain_cli
from scripts import install as cli
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit

PUBLISHED = f"{brain_cli.OK} Brain content refreshed."
UNCHANGED = "No changes (content unchanged or source empty)."


def _run(action: str) -> None:
    cli._cmd_brain(argparse.Namespace(action=action))


def _breaks(event: Event) -> Any:
    raise RuntimeError(event.name)


@pytest.mark.feature("connector-brain-command")
@pytest.mark.parametrize("switch", ["", "off", "project-rules"])
def test_a_home_that_names_no_brain_still_asks_the_installed_connector(
    switch: str,
    home: Homes,
    install: Install,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_CONNECTORS", switch)
    fake = Fake(says={"refresh": [Block("connector text")]})
    install(brain=fake)
    home()
    _run("status")
    _run("refresh")
    said = capsys.readouterr()
    assert "  connector:  brain" in said.out.splitlines()
    assert said.out.splitlines()[-1] == PUBLISHED
    assert said.err == ""
    assert fake.asked() == ["status", "refresh"]


@pytest.mark.feature("connector-brain-command")
def test_a_refresh_tells_whether_the_connector_said_anything(
    home: Homes, install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = Fake(says={"refresh": [Block("connector text")]})
    install(brain=fake)
    home({"brain": {}})
    _run("refresh")
    fake.says = {"refresh": []}
    _run("refresh")
    assert capsys.readouterr().out.splitlines() == [PUBLISHED, UNCHANGED]


@pytest.mark.feature("connector-brain-command")
def test_the_status_is_the_one_of_the_connector(
    home: Homes, install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    install(brain=Fake())
    home({"brain": {"every": 7}})
    _run("status")
    said = capsys.readouterr()
    assert said.out.splitlines() == [
        "  connector:  brain",
        "  every:      7",
        "  max_bytes:  4096",
        "  loaded:     True",
        "  facets:     []",
        "  brain_route_resolution_failures: 0",
        "  cache_scope_mismatch_total: 0",
        "  asked:      1",
    ]
    assert said.err == ""


@pytest.mark.feature("connector-brain-command")
def test_a_connector_that_fails_is_named(home: Homes, install: Install, capsys: pytest.CaptureFixture[str]) -> None:
    install(brain=Fake(does={"refresh": _breaks, "status": _breaks}))
    home({"brain": {}})
    _run("status")
    assert "  fault:      RuntimeError" in capsys.readouterr().out.splitlines()
    with pytest.raises(SystemExit) as ended:
        _run("refresh")
    said = capsys.readouterr()
    assert ended.value.code == 1
    assert (said.out, said.err) == ("", "Error: connector 'brain' failed: RuntimeError\n")


@pytest.mark.feature("connector-brain-command")
@pytest.mark.parametrize("named", [{}, {"brain": {}}], ids=["not named", "named"])
def test_a_brain_that_is_not_installed_is_said_and_never_taken_for_an_empty_one(
    named: dict[str, Any], home: Homes, install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    install()
    home(named)
    _run("status")
    lines = capsys.readouterr().out.splitlines()
    assert "  loaded:     False" in lines
    assert any(line.startswith("  fault:      no connector 'brain' is installed") for line in lines)
    with pytest.raises(SystemExit) as ended:
        _run("refresh")
    said = capsys.readouterr()
    assert ended.value.code == 1
    assert said.out == ""
    assert said.err.startswith("Error: no connector 'brain' is installed")
