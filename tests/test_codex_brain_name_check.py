"""The fresh session check that a Codex install gives up the name of the direct brain the shared server took over."""

from pathlib import Path

import pytest

from scripts.feature_checks import codex_brain_name
from scripts.profiles import installed_servers
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("brain-server-installed-home")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["codex-brain-name"] is codex_brain_name.read
    assert codex_brain_name.read() is True


@pytest.mark.feature("brain-server-installed-home")
@pytest.mark.parametrize("kept_on_record", [False, True])
def test_the_check_fails_once_the_name_stays_on_record(monkeypatch: pytest.MonkeyPatch, kept_on_record: bool) -> None:
    if kept_on_record:
        monkeypatch.setattr(installed_servers, "_give_up", lambda _target: None)
    assert codex_brain_name.played(Path.home()) is not kept_on_record


@pytest.mark.feature("brain-server-installed-home")
def test_the_check_writes_nothing_outside_its_folder(tmp_path: Path) -> None:
    assert codex_brain_name.played(tmp_path / "elsewhere") is False
    assert not (Path.home() / ".codex" / "config.toml").exists()
