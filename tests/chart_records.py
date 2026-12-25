"""Check that the chart with no value set runs on its NATS records and holds no Redis; exit 1 with each fault."""

import subprocess
import sys
from typing import Any

import yaml

RELEASE = "swarm"
STORE = "AGENTIHOOKS_SWARM_STORE"
CREATE = "AGENTIHOOKS_SWARM_STORE_CREATE"
SETTINGS = {
    STORE: "records",
    CREATE: "1",
    "AGENTIHOOKS_BUS": "nats",
    "AGENTIHOOKS_BUS_URL": f"nats://{RELEASE}-nats:4222",
}
EVERY = [
    "hub.enabled=true",
    "api.enabled=true",
    "auth.enabled=true",
    "worker.enabled=true",
    "worker.replicas=1",
    "ledger.tls.secretName=ledger-tls",
    "hive.join.enabled=true",
    "hive.join.tlsSecretName=join-tls",
    "hive.join.ingressFrom[0].ipBlock.cidr=10.0.0.0/8",
    "controller.terminalCa.secretName=ca",
    "controller.terminalCa.key=user_ca",
    "controller.jump.enabled=true",
    "controller.jump.address=jump.example:22",
    "controller.jump.ingressFrom[0].ipBlock.cidr=10.0.0.0/8",
]
NOT_SWARM = ("jump",)
EXPLICIT = "an explicit store"
KEPT = {
    EXPLICIT: [f"controller.env.{STORE}=records"],
    "a Redis address": ["redis.url=redis://redis.example:6379/0"],
    "a Redis Secret": ["redis.existingSecret.name=swarm-redis", "redis.existingSecret.key=url"],
}
REFUSED = {
    "the bundled Redis": (["redis.enabled=true"], "redis.enabled"),
    "no NATS address": (["nats.enabled=false"], "hub.bus.url"),
}


def render(chart: str, sets: list[str]) -> subprocess.CompletedProcess[str]:
    flags = [part for one in sets for part in ("--set", one)]
    return subprocess.run(["helm", "template", RELEASE, chart, *flags], capture_output=True, text=True)


def documents(text: str) -> list[dict[str, Any]]:
    return [found for found in yaml.safe_load_all(text) if found]


def containers(docs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The env rows of each container of the chart's own workloads."""
    found: dict[str, list[dict[str, Any]]] = {}
    for doc in docs:
        own = doc["metadata"].get("labels", {}).get("app.kubernetes.io/name") == "agentihooks-swarm"
        if not own or doc["kind"] not in ("Deployment", "StatefulSet"):
            continue
        pod = doc["spec"]["template"]["spec"]
        for container in [*pod.get("initContainers", []), *pod["containers"]]:
            if container["name"] not in NOT_SWARM:
                found[f"{doc['metadata']['name']}/{container['name']}"] = container.get("env", [])
    return found


def default_faults(chart: str, name: str, sets: list[str]) -> list[str]:
    result = render(chart, sets)
    if result.returncode:
        return [f"{name} does not render: {result.stderr.strip()}"]
    docs = documents(result.stdout)
    named = [f"{doc['kind']} {doc['metadata']['name']}" for doc in docs if "redis" in doc["metadata"]["name"]]
    found = [f"{name} renders {one}" for one in named]
    if "REDIS_URL" in result.stdout or "redis:" in result.stdout:
        found.append(f"{name} names a Redis address or image")
    for container, rows in containers(docs).items():
        names = [row["name"] for row in rows]
        found += [f"{name}: {container} sets {one} twice" for one in sorted({n for n in names if names.count(n) > 1})]
        held = {row["name"]: row.get("value") for row in rows}
        found += [
            f"{name}: {container} has {key}={held.get(key)}, expected {value}"
            for key, value in SETTINGS.items()
            if held.get(key) != value
        ]
    return found


def kept_faults(chart: str) -> list[str]:
    """A release that names its own store or its own Redis gets no setting it did not ask for."""
    found: list[str] = []
    for name, sets in KEPT.items():
        result = render(chart, sets)
        if result.returncode:
            found.append(f"{name} does not render: {result.stderr.strip()}")
        elif CREATE in result.stdout:
            found.append(f"{name} still lets a process create a fresh store")
        elif name != EXPLICIT and f"name: {STORE}" in result.stdout:
            found.append(f"{name} is given a store setting it did not name")
    return found


def refusal_faults(chart: str) -> list[str]:
    found: list[str] = []
    for name, (sets, words) in REFUSED.items():
        result = render(chart, sets)
        if result.returncode == 0 or words not in result.stderr:
            found.append(f"the chart renders with {name} instead of naming {words}")
    return found


def problems(chart: str) -> list[str]:
    return [
        *default_faults(chart, "the chart with no value set", []),
        *default_faults(chart, "the chart with every swarm workload on", EVERY),
        *kept_faults(chart),
        *refusal_faults(chart),
    ]


if __name__ == "__main__":
    faults = problems(sys.argv[1] if len(sys.argv) > 1 else "deploy/helm/agentihooks-swarm")
    for fault in faults:
        print(fault, file=sys.stderr)
    if faults:
        sys.exit(1)
    print("the chart with no value set keeps the swarm's keys in its own NATS and holds no Redis")
