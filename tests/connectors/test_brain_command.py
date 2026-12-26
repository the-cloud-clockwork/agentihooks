"""``agentihooks brain`` asks the brain connector where the home names one, and the adapter where it names none."""

import argparse
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.connectors.contract import Block, Event
from hooks.context.brain_adapter import BrainEntry
from hooks.context.broadcast import list_broadcasts
from scripts import brain_cli
from scripts import install as cli
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit

ADAPTER_STATUS = {
    "enabled": True,
    "source_type": "file",
    "source_path": "/brain",
    "channel": "brain",
    "entry_count": 2,
    "content_hash": "",
    "refresh_tool_calls": 20,
}
ADAPTER_LINES = [
    "  enabled:    True",
    "  source:     file → /brain",
    "  channel:    brain",
    "  entries:    2",
    "  hash:       (none)",
    "  refresh:    every 20 tool calls",
]
PUBLISHED = f"{brain_cli.OK} Brain content refreshed and published."
UNCHANGED = "No changes (content unchanged or source empty)."


@pytest.fixture(autouse=True)
def adapter(monkeypatch: pytest.MonkeyPatch) -> None:
    """The adapter of this machine: one entry in its source and a status of its own."""
    source = Mock(fetch=Mock(return_value=[BrainEntry("one", "Feed", "adapter text")]))
    monkeypatch.setattr("hooks.context.brain_adapter._get_source", Mock(return_value=source))
    monkeypatch.setattr("hooks.context.brain_adapter.get_status", Mock(return_value=ADAPTER_STATUS))


def _run(action: str) -> None:
    cli._cmd_brain(argparse.Namespace(action=action))


def _sources() -> list[str]:
    return [str(row["source"]) for row in list_broadcasts()]


def _breaks(event: Event) -> Any:
    raise RuntimeError(event.name)


@pytest.mark.feature("connector-brain-command")
def test_a_home_without_a_brain_connector_reads_as_before(
    home: Homes, install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    install(brain=Fake())
    home()
    _run("status")
    _run("refresh")
    _run("refresh")
    said = capsys.readouterr()
    assert said.out.splitlines() == [*ADAPTER_LINES, PUBLISHED, UNCHANGED]
    assert said.err == ""
    assert _sources() == ["brain-adapter"]


@pytest.mark.feature("connector-brain-command")
def test_a_refresh_publishes_the_blocks_of_the_connector_and_none_of_the_adapter(
    home: Homes, install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    install(brain=Fake(says={"refresh": [Block("connector text", channel="brain")]}))
    home({"brain": {}})
    _run("refresh")
    _run("refresh")
    assert capsys.readouterr().out.splitlines() == [PUBLISHED, UNCHANGED]
    assert _sources() == ["connector:brain"]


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
        "  asked:      1",
    ]
    assert said.err == ""


@pytest.mark.feature("connector-brain-command")
def test_a_connector_that_fails_is_named_and_the_adapter_stays_out(
    home: Homes, install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    install(brain=Fake(does={"refresh": _breaks, "status": _breaks}))
    home({"brain": {}})
    _run("status")
    assert "  fault:      RuntimeError" in capsys.readouterr().out.splitlines()
    with pytest.raises(SystemExit) as ended:
        _run("refresh")
    said = capsys.readouterr()
    assert ended.value.code == 1
    assert (said.out, said.err) == ("", "Error: connector 'brain' failed: RuntimeError\n")
    assert _sources() == []


@pytest.mark.feature("connector-brain-command")
def test_a_connector_that_does_not_load_is_named_before_the_adapter_answers(
    home: Homes, install: Install, capsys: pytest.CaptureFixture[str]
) -> None:
    install()
    home({"brain": {}})
    _run("status")
    _run("refresh")
    said = capsys.readouterr()
    assert said.out.splitlines() == [*ADAPTER_LINES, PUBLISHED]
    warnings = said.err.splitlines()
    assert len(warnings) == 2
    for line in warnings:
        assert line.startswith("Warning: no connector 'brain' is installed")
        assert line.endswith("; the brain adapter answers in its place")
