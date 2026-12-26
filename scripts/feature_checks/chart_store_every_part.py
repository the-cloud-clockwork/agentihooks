"""Live check that the newest published dev chart gives a store named once to every part that opens it."""

import json
from typing import Any

import yaml

from scripts.feature_checks import chart_refuses_redis

PARTS = {"wait", "controller", "hub", "ledger", "api", "hive-join"}
HELD = {
    "AGENTIHOOKS_BUS_URL": {"name": "probe", "key": "address"},
    "AGENTIHOOKS_BUS_CREDENTIALS": {"name": "probe", "key": "login"},
}
ON = "nats.enabled=false,hub.enabled=true,api.enabled=true,hive.join.enabled=true,hive.join.tlsSecretName=probe"
LISTS = {
    "controller.secretEnv": [{"name": name, "secretName": at["name"], "key": at["key"]} for name, at in HELD.items()],
    "ledger.env": {"AGENTIHOOKS_SWARM_DATABASE_URL": "postgresql://probe@db/probe"},
    "hive.join.ingressFrom": [{"ipBlock": {"cidr": "10.0.0.0/24"}}],
}
NOTHING: dict[str, Any] = {}


def holders(text: str) -> dict[str, dict[str, Any]]:
    """The Secret key behind each name of the store, by the container of a rendered workload that gets one."""
    found: dict[str, dict[str, Any]] = {}
    for item in yaml.safe_load_all(text):
        pod = (((item or NOTHING).get("spec") or NOTHING).get("template") or NOTHING).get("spec") or NOTHING
        for each in (*(pod.get("initContainers") or ()), *(pod.get("containers") or ())):
            rows = [row for row in each.get("env") or () if row["name"] in HELD]
            if rows:
                found[each["name"]] = {row["name"]: row.get("valueFrom", NOTHING).get("secretKeyRef") for row in rows}
    return found


def told() -> bool:
    """Whether the controller, hub, ledger, API and join all get an address and login the controller has in a Secret."""
    lists = [word for path, value in LISTS.items() for word in ("--set-json", f"{path}={json.dumps(value)}")]
    with chart_refuses_redis.published() as chart:
        rendered = chart_refuses_redis.helm("template", "swarm", chart, "--set", ON, *lists)
    return rendered.returncode == 0 and holders(rendered.stdout) == dict.fromkeys(PARTS, HELD)
