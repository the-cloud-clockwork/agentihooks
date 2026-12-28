import subprocess
from typing import Any

import yaml

from scripts.feature_checks.chart_refuses_redis import helm, published

SCHEDULE = "17 */6 * * *"
VALUES = {
    "backup.schedule": SCHEDULE,
    "backup.endpoint": "https://object-store.invalid:9000",
    "backup.bucket": "swarm-backups",
    "backup.credentialsSecret.name": "backup-object-store",
    "backup.storeSizeGi": "10",
    "backup.scratchSizeGi": "32",
    "hub.bus.url": "nats://message-server.invalid:4222",
}


def _render(chart: str, enabled: bool) -> subprocess.CompletedProcess[str]:
    command = ["template", "swarm", chart]
    if enabled:
        command.extend(["--set", "backup.enabled=true", "--set", "nats.enabled=false"])
        for key, value in VALUES.items():
            command.extend(["--set-string", f"{key}={value}"])
    return helm(*command)


def _holds(result: subprocess.CompletedProcess[str], enabled: bool) -> bool:
    if result.returncode:
        return False
    documents: list[Any] = [item for item in yaml.safe_load_all(result.stdout) if item]
    if any(item.get("kind") == "CronJob" for item in documents):
        return False
    controllers = [
        item
        for item in documents
        if item.get("kind") == "Deployment"
        and item.get("metadata", {}).get("labels", {}).get("app.kubernetes.io/component") == "controller"
    ]
    if len(controllers) != 1:
        return False
    containers = controllers[0]["spec"]["template"]["spec"]["containers"]
    env = [entry for container in containers if container["name"] == "controller" for entry in container.get("env", [])]
    configured = [entry for entry in env if entry["name"].startswith("AGENTIHOOKS_BACKUP_")]
    if not enabled:
        return not configured
    return [entry for entry in configured if entry["name"] == "AGENTIHOOKS_BACKUP_SCHEDULE"] == [
        {"name": "AGENTIHOOKS_BACKUP_SCHEDULE", "value": SCHEDULE}
    ]


def told() -> bool:
    with published() as chart:
        return all(_holds(_render(chart, enabled), enabled) for enabled in (False, True))
