import subprocess
from contextlib import nullcontext
from pathlib import Path
from typing import Any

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


def backup_render(*command: str) -> subprocess.CompletedProcess[str]:
    enabled = "backup.enabled=true" in command
    env = [{"name": "AGENTIHOOKS_BACKUP_SCHEDULE", "value": "17 */6 * * *"}] if enabled else []
    controller = {
        "kind": "Deployment",
        "metadata": {"labels": {"app.kubernetes.io/component": "controller"}},
        "spec": {"template": {"spec": {"containers": [{"name": "controller", "env": env}]}}},
    }
    return subprocess.CompletedProcess(list(command), 0, yaml.safe_dump(controller), "")


@pytest.mark.feature("jetstream-backup-schedule-chart")
@pytest.mark.parametrize("broken", ["", "default", "enabled", "cron", "render"])
def test_published_backup_check_detects_missing_or_default_schedule(
    monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    from scripts.feature_checks import jetstream_backup_scheduler as check

    def render(*command: str) -> subprocess.CompletedProcess[str]:
        result = backup_render(*command)
        enabled = "backup.enabled=true" in command
        document: Any = yaml.safe_load(result.stdout)
        env = document["spec"]["template"]["spec"]["containers"][0]["env"]
        if broken == "default" and not enabled:
            env.append({"name": "AGENTIHOOKS_BACKUP_SCHEDULE", "value": "17 */6 * * *"})
        if broken == "enabled" and enabled:
            env.clear()
        if broken == "cron":
            document["kind"] = "CronJob"
        return subprocess.CompletedProcess(list(command), int(broken == "render"), yaml.safe_dump(document), "")

    monkeypatch.setattr(check, "published", lambda: nullcontext("chart.tgz"))
    monkeypatch.setattr(check, "helm", render)
    assert check.told() is (not broken)
