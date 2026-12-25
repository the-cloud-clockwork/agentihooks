"""The chart with no value set runs the swarm on its bundled NATS and holds no Redis; one that names its store or a
Redis keeps what it named."""

import json
import subprocess
import sys
from typing import Any

import yaml

RELEASE = "swarm"
STORE, CREATE = "AGENTIHOOKS_SWARM_STORE", "AGENTIHOOKS_SWARM_STORE_CREATE"
BUS, BUS_URL, REDIS_URL = "AGENTIHOOKS_BUS", "AGENTIHOOKS_BUS_URL", "AGENTIHOOKS_SWARM_REDIS_URL"
DEFAULTS = {STORE: "records", CREATE: "1", BUS: "nats", BUS_URL: f"nats://{RELEASE}-nats:4222"}
EVERY = ["--set", "hub.enabled=true", "--set", "api.enabled=true", "--set", "hive.join.enabled=true"]
EVERY += ["--set-json", 'ledger.env={"AGENTIHOOKS_SWARM_DATABASE_URL": "postgresql://ledger@db/ledger"}']
EVERY += ["--set", "hive.join.tlsSecretName=join-tls"]
EVERY += ["--set-json", 'hive.join.ingressFrom=[{"ipBlock": {"cidr": "10.0.0.0/24"}}]']
EVERY += ["--set", "workers.replicas=1", "--set", "workers.credentialSecret.name=member"]
EVERY += ["--set", "workers.credentialSecret.key=credential"]
OWN = {STORE: "records", BUS: "nats", BUS_URL: "tls://bus.example:4222"}
REDIS = ["--set", "redis.url=redis://keys.example:6379/0"]
REDIS += ["--set", "hive.join.memberRedisUrl=redis://keys.example:6379/0"]


def render(chart: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["helm", "template", RELEASE, chart, *extra], capture_output=True, text=True)


def containers(text: str) -> dict[str, list[dict[str, Any]]]:
    """The settings of every container that runs the swarm image, by workload and container name."""
    found: dict[str, list[dict[str, Any]]] = {}
    for item in yaml.safe_load_all(text):
        pod = ((item or {}).get("spec") or {}).get("template", {}).get("spec") or {}
        for each in [*pod.get("initContainers", []), *pod.get("containers", [])]:
            names = [row["name"] for row in each.get("env") or []]
            if "AGENTIHOOKS_DEPLOYMENT" in names:
                found[f"{item['kind']} {item['metadata']['name']} {each['name']}"] = each["env"]
    return found


def default_problems(chart: str, *extra: str) -> list[str]:
    result = render(chart, *extra)
    if result.returncode:
        return [f"the chart with no store named does not render: {result.stderr.strip()}"]
    found = [f"the default chart still says {line.strip()}" for line in result.stdout.splitlines() if "redis" in line]
    held = containers(result.stdout)
    if not held:
        found.append("no container of the default chart carries the swarm's settings")
    for name, rows in held.items():
        for key, value in DEFAULTS.items():
            if (given := [row.get("value") for row in rows if row["name"] == key]) != [value]:
                found.append(f"{name} has {key} {given}, expected once {value}")
    return found


def named_problems(chart: str) -> list[str]:
    found: list[str] = []
    own = render(chart, *EVERY, "--set-json", f"controller.env={json.dumps(OWN)}")
    if own.returncode:
        return [f"the chart with its own store does not render: {own.stderr.strip()}"]
    for name, rows in containers(own.stdout).items():
        if any(row["name"] == CREATE for row in rows):
            found.append(f"{name} may open a fresh store although the release names its own")
        if "-ledger" in name and any(row["name"] == STORE for row in rows):
            found.append(f"{name} gets a store the release did not give it")
    kept = render(chart, *EVERY, *REDIS)
    if kept.returncode:
        return [*found, f"the chart with a Redis address does not render: {kept.stderr.strip()}"]
    for name, rows in containers(kept.stdout).items():
        names = [row["name"] for row in rows]
        joined = name.endswith(" worker-hive")
        if (REDIS_URL not in names and not joined) or STORE in names or CREATE in names:
            found.append(f"{name} does not keep the Redis the release names")
    return found


def nats_problems(chart: str) -> list[str]:
    items = [item for item in yaml.safe_load_all(render(chart).stdout) if item]
    pods = [item for item in items if item["kind"] == "StatefulSet" and item["metadata"]["name"] == f"{RELEASE}-nats"]
    if not pods:
        return ["the default chart renders no bundled NATS"]
    found: list[str] = []
    server = next(c for c in pods[0]["spec"]["template"]["spec"]["containers"] if c["name"] == "nats")
    if not {"requests", "limits"} <= set(server.get("resources") or {}):
        found.append("the bundled NATS, the only store, has no requests and limits")
    labels = pods[0]["spec"]["template"]["metadata"]["labels"]
    policies = [item["spec"] for item in items if item["kind"] == "NetworkPolicy"]
    chosen = [spec for spec in policies if (spec["podSelector"].get("matchLabels") or {}).items() <= labels.items()]
    if not any(spec["podSelector"].get("matchLabels") for spec in chosen):
        found.append("no network policy covers the bundled NATS")
    return found


def problems(chart: str) -> list[str]:
    return [*default_problems(chart), *default_problems(chart, *EVERY), *named_problems(chart), *nats_problems(chart)]


if __name__ == "__main__":
    failures = problems(sys.argv[1])
    for line in failures:
        print(line, file=sys.stderr)
    if failures:
        sys.exit(1)
    print("the default chart runs every swarm container on its bundled NATS with no Redis")
