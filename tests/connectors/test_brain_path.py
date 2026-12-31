"""The brain reaches a session through its connector alone; the older adapter inside agentihooks is gone."""

from pathlib import Path
from typing import Any

import pytest

from hooks.connectors import brain
from hooks.connectors.host import Caller
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("connector-brain-path")
def test_no_code_names_the_brain_adapter() -> None:
    sources = [path for top in ("hooks", "scripts") for path in (ROOT / top).rglob("*.py")]
    assert len(sources) > 100
    assert [str(path) for path in sources if "brain_adapter" in path.read_text(encoding="utf-8")] == []
    assert not [name for name in ("brain_adapter", "amygdala_hook") if (ROOT / f"hooks/context/{name}.py").exists()]


@pytest.mark.feature("connector-brain-path")
@pytest.mark.parametrize(
    ("named", "installed", "served"),
    [
        ({}, {"brain": Fake()}, False),
        ({"fake": {}}, {"fake": Fake()}, False),
        ({"brain": {}}, {}, False),
        ({"brain": {}}, {"brain": object()}, False),
        ({"brain": {}}, {"brain": Fake()}, True),
    ],
    ids=["none", "another", "missing", "broken", "loads"],
)
def test_a_brain_serves_only_the_home_that_names_one_that_loads(
    named: dict[str, Any], installed: dict[str, Any], served: bool, home: Homes, install: Install
) -> None:
    install(**installed)
    assert brain.served(Caller(home(named), "", "", "claude")) is served
