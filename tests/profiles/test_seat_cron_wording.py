from pathlib import Path

import pytest

from scripts import install


@pytest.mark.unit
@pytest.mark.feature("profile-seat-cron-wording")
def test_installed_default_watching_uses_durable_seat_crons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(install, "STATE_JSON", tmp_path / "state.json")
    monkeypatch.setattr(install, "AGENTIHOOKS_STATE_DIR", tmp_path)
    monkeypatch.setattr(install, "CLAUDE_HOME", tmp_path)
    profile = Path(__file__).resolve().parents[2] / "profiles" / "default"
    install._install_system_prompt(profile, "default")
    installed = (tmp_path / "CLAUDE.md").read_text()
    watching = installed.split("## Process Watching\n", 1)[1].split("\n## ", 1)[0]
    assert "Async waits (builds, rollouts, CI runs)" in watching
    assert "`Monitor` tool" in watching
    assert "durable seat crons" in watching
    assert "agentihooks cron add --seat <seat>@<slug>" in watching
    assert "swarm" in watching
    assert "CronCreate" not in watching
