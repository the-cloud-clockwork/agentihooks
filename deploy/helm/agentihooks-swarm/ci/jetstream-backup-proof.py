import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml


def render(chart: Path, values: dict[str, str]) -> subprocess.CompletedProcess[str]:
    command = ["helm", "template", "backup-proof", str(chart)]
    for key, value in values.items():
        command.extend(["--set-string", f"{key}={value}"])
    return subprocess.run(command, capture_output=True, text=True, check=False)


def jobs(result: subprocess.CompletedProcess[str]) -> list[dict[str, Any]]:
    assert result.returncode == 0, result.stderr
    return [item for item in yaml.safe_load_all(result.stdout) if item and item.get("kind") == "CronJob"]


def configured_job(chart: Path, values: dict[str, str]) -> dict[str, Any]:
    rendered = jobs(render(chart, values))
    assert len(rendered) == 1, "enabled backup must render exactly one CronJob"
    job = rendered[0]
    spec = job["spec"]
    assert spec["schedule"] == "17 */6 * * *"
    assert spec["concurrencyPolicy"] == "Forbid"
    pod = spec["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    capture = pod["initContainers"][0]
    upload = pod["containers"][0]
    assert capture["image"].endswith(":release")
    assert upload["image"].startswith("minio/mc:")
    for container in (capture, upload):
        security = container["securityContext"]
        assert security["allowPrivilegeEscalation"] is False
        assert security["capabilities"]["drop"] == ["ALL"]
        assert container["resources"]["requests"]["cpu"]
        assert container["resources"]["requests"]["memory"]
        assert container["volumeMounts"][0]["name"] == "archive"
    capture_env = {item["name"]: item for item in capture["env"]}
    assert capture_env["AGENTIHOOKS_BUS_CREDENTIALS"]["valueFrom"]["secretKeyRef"] == {
        "name": "backup-bus",
        "key": "nats.creds",
    }
    assert set(capture_env) == {"AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_BUS_CREDENTIALS"}
    upload_env = {item["name"]: item for item in upload["env"]}
    expected = {
        "BACKUP_ENDPOINT": "http://minio:9000",
        "BACKUP_BUCKET": "swarm-backups",
        "BACKUP_PREFIX": "jetstream",
        "BACKUP_RETENTION": "14d",
    }
    for name, value in expected.items():
        assert upload_env[name]["value"] == value
    for name, key in (("BACKUP_ACCESS_KEY", "access-key"), ("BACKUP_SECRET_KEY", "secret-key")):
        assert upload_env[name]["valueFrom"]["secretKeyRef"] == {
            "name": "backup-object-store",
            "key": key,
        }
    assert "capture(" in capture["args"][0]
    assert "credentials_from" in capture["args"][0]
    assert "mc mirror" in upload["args"][0]
    assert "--older-than" in upload["args"][0]
    assert "capture-id" in upload["args"][0]
    assert any(item["name"] == "archive" and "emptyDir" in item for item in pod["volumes"])
    return capture_env


def prove(chart: Path) -> None:
    assert not jobs(render(chart, {})), "default install must omit backup scheduling"
    values = {
        "backup.enabled": "true",
        "backup.schedule": "17 */6 * * *",
        "backup.endpoint": "http://minio:9000",
        "backup.bucket": "swarm-backups",
        "backup.prefix": "jetstream",
        "backup.retention": "14d",
        "backup.credentialsSecret.name": "backup-object-store",
        "backup.busCredentialsSecret.name": "backup-bus",
        "backup.busCredentialsSecret.key": "nats.creds",
    }
    capture_env = configured_job(chart, values)
    assert capture_env["AGENTIHOOKS_BUS_URL"]["value"] == "nats://backup-proof-nats:4222"
    external = configured_job(chart, values | {"nats.enabled": "false", "hub.bus.url": "nats://external:4222"})
    assert external["AGENTIHOOKS_BUS_URL"]["value"] == "nats://external:4222"
    assert not jobs(render(chart, values | {"hiveOnly": "true"}))
    for key in ("backup.bucket", "backup.endpoint", "backup.credentialsSecret.name"):
        refused = render(chart, values | {key: ""})
        assert refused.returncode != 0 and key in refused.stderr, f"missing {key} must refuse"
    refused = render(chart, values | {"nats.enabled": "false"})
    assert refused.returncode != 0 and "hub.bus.url" in refused.stderr
    print("JetStream backup chart proof passed: defaults, configured job, secrets, retention, NATS and hive isolation")


if __name__ == "__main__":
    prove(Path(sys.argv[1]))
