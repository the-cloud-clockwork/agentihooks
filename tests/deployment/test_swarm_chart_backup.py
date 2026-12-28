from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / "deploy/helm/agentihooks-swarm"


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_existing_releases_keep_backup_disabled() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert values.get("backup", {}).get("enabled", False) is False
    assert values["hiveOnly"] is False


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_backup_render_proof_is_wired_into_chart_ci() -> None:
    smoke = (CHART / "ci/kind-smoke.sh").read_text()
    assert 'python3 "$chart/ci/jetstream-backup-proof.py" "$chart"' in smoke


@pytest.mark.feature("jetstream-backup-schedule-chart")
def test_enabled_backup_is_connected_to_controller_scheduler() -> None:
    template = (CHART / "templates" / "controller.yaml").read_text()
    for name in (
        "AGENTIHOOKS_BACKUP_SCHEDULE",
        "AGENTIHOOKS_BACKUP_BUCKET",
        "AGENTIHOOKS_BACKUP_PREFIX",
        "AGENTIHOOKS_BACKUP_ENDPOINT",
        "AGENTIHOOKS_BACKUP_RETENTION_SECONDS",
        "AGENTIHOOKS_BACKUP_SCRATCH_BYTES",
        "AGENTIHOOKS_BACKUP_ACCESS_KEY",
        "AGENTIHOOKS_BACKUP_SECRET_KEY",
    ):
        assert name in template
    assert "backup-scratch" in template
    assert "credentialsSecret" in template
    assert not (CHART / "templates" / "jetstream-backup.yaml").exists()
