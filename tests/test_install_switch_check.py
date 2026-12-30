"""The fresh session check of the reinstall answers no once an install takes the old command away or strands its path."""

import shutil
from pathlib import Path

import pytest

from scripts import updater
from scripts.feature_checks import install_switch
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("install-keeps-command")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["install-keeps-command"] is install_switch.kept
    assert install_switch.kept() is True


@pytest.mark.feature("install-keeps-command")
def test_the_check_fails_once_a_retired_environment_leaves_no_link(monkeypatch: pytest.MonkeyPatch) -> None:
    def remove(tools: Path, _stage: Path) -> None:
        shutil.rmtree(tools / ".agentihooks-old")

    monkeypatch.setattr(updater, "_retire_tools", remove)

    assert install_switch.kept() is False


@pytest.mark.feature("install-keeps-command")
def test_the_check_fails_once_the_new_command_is_not_published(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(updater, "_publish_tool", lambda _entries, _binary: None)

    assert install_switch.kept() is False
