"""The fresh session check that the brain command asks the brain connector only where the home names it."""

import sys

import pytest

from scripts.feature_checks import brain_command
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

ALWAYS = "from unittest.mock import patch\nfrom scripts import entry\n"
ALWAYS += "with patch('hooks.connectors.brain.served', return_value={}):\n    entry.main()"


@pytest.mark.feature("connector-brain-command")
def test_the_registered_check_holds_and_fails_on_each_planted_fault(monkeypatch: pytest.MonkeyPatch) -> None:
    def holds() -> bool:
        return fresh_proof._observe("brain-command-asks-connector")

    assert holds() is True
    for served in (False, True):
        with monkeypatch.context() as planted:
            planted.setattr(brain_command, "COMMAND", [sys.executable, "-c", ALWAYS.format(served)])
            assert holds() is False
