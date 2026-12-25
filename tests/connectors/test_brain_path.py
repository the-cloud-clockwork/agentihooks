"""The brain stays on its adapter until a brain connector that loads serves the home."""

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import config
from hooks.context import amygdala_hook, brain_adapter
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> dict[str, Mock]:
    """The adapter with its source, its project text and its alert check replaced."""
    monkeypatch.setattr(config, "BRAIN_ENABLED", True)
    monkeypatch.setattr(config, "BRAIN_REFRESH_TOOL_CALLS", 2)
    steps = {
        "start": Mock(return_value=True),
        "refresh": Mock(return_value={"created_ids": []}),
        "alert": Mock(return_value=True),
    }
    monkeypatch.setattr(brain_adapter, "force_refresh", steps["start"])
    monkeypatch.setattr(brain_adapter, "_refresh", steps["refresh"])
    monkeypatch.setattr(amygdala_hook, "_check_via_http", steps["alert"])
    monkeypatch.setattr("hooks.context.project_cache.project_context", Mock(return_value=""))
    return steps


def _calls(steps: dict[str, Mock]) -> dict[str, int]:
    brain_adapter.inject_on_session_start("")
    for count in range(1, 5):
        brain_adapter.maybe_refresh_on_tool_call("one", count)
    amygdala_hook.check_amygdala("one")
    return {name: step.call_count for name, step in steps.items()}


@pytest.mark.feature("connector-brain-path")
@pytest.mark.parametrize(
    ("named", "installed"),
    [({}, {}), ({"fake": {}}, {"fake": Fake()}), ({"brain": {}}, {}), ({"brain": {}}, {"brain": object()})],
    ids=["none", "another", "missing", "broken"],
)
def test_the_adapter_works_where_no_brain_connector_loads(
    named: dict[str, Any], installed: dict[str, Any], home: Homes, install: Install, adapter: dict[str, Mock]
) -> None:
    install(**installed)
    home(named)
    assert _calls(adapter) == {"start": 1, "refresh": 2, "alert": 1}


@pytest.mark.feature("connector-brain-path")
def test_the_adapter_stands_back_for_a_brain_connector_that_loads(
    home: Homes, install: Install, adapter: dict[str, Mock], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(amygdala_hook, "_SIGNAL_PATH", "")
    install(brain=Fake())
    home({"brain": {}})
    assert _calls(adapter) == {"start": 0, "refresh": 0, "alert": 0}
