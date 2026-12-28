"""The brain stays on its adapter until a brain connector that loads serves the home."""

from typing import Any
from unittest.mock import Mock

import pytest

from hooks import config
from hooks.context import brain_adapter
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """The read of the adapter, replaced."""
    monkeypatch.setattr(config, "BRAIN_ENABLED", True)
    read = Mock(return_value=True)
    monkeypatch.setattr(brain_adapter, "force_refresh", read)
    return read


@pytest.mark.feature("connector-brain-path")
@pytest.mark.parametrize(
    ("named", "installed"),
    [({}, {}), ({"fake": {}}, {"fake": Fake()}), ({"brain": {}}, {}), ({"brain": {}}, {"brain": object()})],
    ids=["none", "another", "missing", "broken"],
)
def test_the_adapter_works_where_no_brain_connector_loads(
    named: dict[str, Any], installed: dict[str, Any], home: Homes, install: Install, adapter: Mock
) -> None:
    install(**installed)
    home(named)
    assert brain_adapter.inject_on_session_start("") is True
    adapter.assert_called_once_with()


@pytest.mark.feature("connector-brain-path")
def test_the_adapter_stands_back_for_a_brain_connector_that_loads(home: Homes, install: Install, adapter: Mock) -> None:
    install(brain=Fake())
    home({"brain": {}})
    assert brain_adapter.inject_on_session_start("") is False
    adapter.assert_not_called()
