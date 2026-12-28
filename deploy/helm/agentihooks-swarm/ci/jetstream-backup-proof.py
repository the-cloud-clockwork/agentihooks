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
    documents = [item for item in yaml.safe_load_all(result.stdout) if item]
    assert not any(item["kind"] == "CronJob" for item in documents)
    return [
        item
        for item in documents
        if item["kind"] == "Deployment"
        and item["metadata"].get("labels", {}).get("app.kubernetes.io/component") == "controller"
    ]


def configured_job(chart: Path, values: dict[str, str]) -> dict[str, Any]:
    rendered = jobs(render(chart, values))
    assert len(rendered) == 1, "enabled backup needs the controller"
    pod = rendered[0]["spec"]["template"]["spec"]
    container = next(item for item in pod["containers"] if item["name"] == "controller")
    env = {item["name"]: item for item in container["env"]}
    expected = {
        "SCHEDULE": "17 */6 * * *",
        "ENDPOINT": "https://minio:9000",
        "BUCKET": "swarm-backups",
        "PREFIX": "jetstream",
        "RETENTION_SECONDS": "1209600",
        "SCRATCH": "/var/lib/agentihooks-backup",
        "SCRATCH_BYTES": str(32 * 1024**3),
        "CREDENTIALS": "/run/secrets/backup-bus/nats.creds",
    }
    for key, value in expected.items():
        assert env["AGENTIHOOKS_BACKUP_" + key]["value"] == value
    for name, key in (("ACCESS_KEY", "access-key"), ("SECRET_KEY", "secret-key")):
        assert env["AGENTIHOOKS_BACKUP_" + name]["valueFrom"]["secretKeyRef"] == {
            "name": "backup-object-store",
            "key": key,
        }
    scratch = next(item for item in pod["volumes"] if item["name"] == "backup-scratch")
    assert scratch["emptyDir"] == {"sizeLimit": "32Gi"}
    assert {"name": "backup-scratch", "mountPath": "/var/lib/agentihooks-backup"} in container["volumeMounts"]
    assert container["resources"]["requests"]["ephemeral-storage"] == "32Gi"
    assert container["resources"]["limits"]["ephemeral-storage"] == "33Gi"
    assert container["image"].endswith(":release")
    return env


def larger_reservations(chart: Path, values: dict[str, str]) -> None:
    documents = jobs(
        render(
            chart,
            values
            | {
                "controller.resources.requests.ephemeral-storage": "64Gi",
                "controller.resources.limits.ephemeral-storage": "128Gi",
            },
        )
    )
    pod = documents[0]["spec"]["template"]["spec"]
    container = next(item for item in pod["containers"] if item["name"] == "controller")
    assert container["resources"]["requests"]["ephemeral-storage"] == "64Gi"
    assert container["resources"]["limits"]["ephemeral-storage"] == "128Gi"


def prove(chart: Path) -> None:
    default = jobs(render(chart, {}))[0]["spec"]["template"]["spec"]
    container = next(item for item in default["containers"] if item["name"] == "controller")
    assert not any(item["name"].startswith("AGENTIHOOKS_BACKUP_") for item in container["env"])
    values = {
        "image.tag": "release",
        "backup.enabled": "true",
        "backup.schedule": "17 */6 * * *",
        "backup.endpoint": "https://minio:9000",
        "backup.bucket": "swarm-backups",
        "backup.prefix": "jetstream",
        "backup.retentionSeconds": "1209600",
        "backup.credentialsSecret.name": "backup-object-store",
        "backup.busCredentialsSecret.name": "backup-bus",
        "backup.storeSizeGi": "10",
        "backup.scratchSizeGi": "32",
    }
    larger_reservations(chart, values)
    assert configured_job(chart, values)["AGENTIHOOKS_BUS_URL"]["value"] == "nats://backup-proof-nats:4222"
    external = configured_job(chart, values | {"nats.enabled": "false", "hub.bus.url": "nats://external:4222"})
    assert external["AGENTIHOOKS_BUS_URL"]["value"] == "nats://external:4222"
    assert not jobs(render(chart, values | {"hiveOnly": "true"}))
    for key in ("backup.bucket", "backup.endpoint", "backup.credentialsSecret.name"):
        assert render(chart, values | {key: ""}).returncode != 0
    assert render(chart, values | {"backup.scratchSizeGi": "20"}).returncode != 0
    assert render(chart, values | {"backup.storeSizeGi": "1"}).returncode != 0
    assert render(chart, values | {"nats.enabled": "false"}).returncode != 0
    print("JetStream scheduler backup chart proof passed")


if __name__ == "__main__":
    prove(Path(sys.argv[1]))
