import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml


def render(chart: Path, values: dict[str, str], release: str = "backup-proof") -> subprocess.CompletedProcess[str]:
    command = ["helm", "template", release, str(chart)]
    for key, value in values.items():
        option = "--set" if value in ("true", "false") else "--set-string"
        command.extend([option, f"{key}={value}"])
    return subprocess.run(command, capture_output=True, text=True, check=False)


def jobs(result: subprocess.CompletedProcess[str]) -> list[dict[str, Any]]:
    assert result.returncode == 0, result.stderr
    return [item for item in yaml.safe_load_all(result.stdout) if item and item.get("kind") == "CronJob"]


def configured_job(chart: Path, values: dict[str, str]) -> dict[str, Any]:
    rendered = jobs(render(chart, values))
    assert len(rendered) == 1, "enabled backup must render exactly one CronJob"
    spec = rendered[0]["spec"]
    assert spec["schedule"] == "17 */6 * * *"
    assert spec["concurrencyPolicy"] == "Forbid"
    pod = spec["jobTemplate"]["spec"]["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["automountServiceAccountToken"] is False
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert [item["name"] for item in pod["initContainers"]] == ["capture", "configure-store", "upload"]
    capture, configure, upload = pod["initContainers"]
    expire = pod["containers"][0]
    assert expire["name"] == "expire"
    assert capture["image"].endswith(":release")
    for container in (capture, configure, upload, expire):
        security = container["securityContext"]
        assert security["allowPrivilegeEscalation"] is False
        assert security["capabilities"]["drop"] == ["ALL"]
        assert container["resources"]["requests"]["cpu"]
        assert container["resources"]["requests"]["memory"]
    for container in (configure, upload, expire):
        assert container["image"].startswith("minio/mc:")
        assert container["command"] == ["mc"]
        assert container["args"][:2] == ["--config-dir", "/client-config"]
    capture_env = {item["name"]: item for item in capture["env"]}
    assert capture_env["AGENTIHOOKS_BUS_CREDENTIALS"]["valueFrom"]["secretKeyRef"] == {
        "name": "backup-bus",
        "key": "nats.creds",
    }
    assert set(capture_env) == {"AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_BUS_CREDENTIALS"}
    configure_env = {item["name"]: item for item in configure["env"]}
    assert configure_env["BACKUP_ENDPOINT"]["value"] == "http://minio:9000"
    for name, key in (("BACKUP_ACCESS_KEY", "access-key"), ("BACKUP_SECRET_KEY", "secret-key")):
        assert configure_env[name]["valueFrom"]["secretKeyRef"] == {
            "name": "backup-object-store",
            "key": key,
        }
    for container in (upload, expire):
        env = {item["name"]: item for item in container["env"]}
        assert env["BACKUP_BUCKET"]["value"] == "swarm-backups"
        assert env["BACKUP_PREFIX"]["value"] == "jetstream"
    upload_env = {item["name"]: item for item in upload["env"]}
    assert upload_env["CAPTURE_ID"]["valueFrom"]["fieldRef"]["fieldPath"] == "metadata.uid"
    assert configure["args"][2:] == [
        "alias",
        "set",
        "backup",
        "$(BACKUP_ENDPOINT)",
        "$(BACKUP_ACCESS_KEY)",
        "$(BACKUP_SECRET_KEY)",
    ]
    assert upload["args"][2:] == ["mirror", "/archive/data", "backup/$(BACKUP_BUCKET)/$(BACKUP_PREFIX)/$(CAPTURE_ID)/"]
    assert expire["args"][2:] == [
        "rm",
        "--recursive",
        "--force",
        "--older-than",
        "14d",
        "backup/$(BACKUP_BUCKET)/$(BACKUP_PREFIX)/",
    ]
    assert "capture(" in capture["args"][0]
    assert "credentials_from" in capture["args"][0]
    assert "manifest.digest" in capture["args"][0]
    assert capture["volumeMounts"][0] == {"name": "archive", "mountPath": "/archive"}
    assert upload["volumeMounts"][0] == {"name": "archive", "mountPath": "/archive", "readOnly": True}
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
    long_name = jobs(render(chart, values, "b" * 53))[0]["metadata"]["name"]
    assert len(long_name) <= 52 and long_name.endswith("-js-backup")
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
