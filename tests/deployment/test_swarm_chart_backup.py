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
