"""Live check that the newest published dev chart gives a store named once to every part that opens it."""

import json
import re

from scripts.feature_checks import chart_refuses_redis

PARTS = frozenset({"controller", "hub", "ledger", "api", "hive-join"})
HELD = {"AGENTIHOOKS_BUS_URL": "probe-address", "AGENTIHOOKS_BUS_CREDENTIALS": "probe-login"}
COMPONENT = re.compile(r"app\.kubernetes\.io/component: (\S+)")
ON = "nats.enabled=false,hub.enabled=true,api.enabled=true,hive.join.enabled=true,hive.join.tlsSecretName=probe"
LISTS = {
    "controller.secretEnv": [{"name": name, "secretName": "probe", "key": key} for name, key in HELD.items()],
    "ledger.env": {"AGENTIHOOKS_SWARM_DATABASE_URL": "postgresql://probe@db/probe"},
    "hive.join.ingressFrom": [{"ipBlock": {"cidr": "10.0.0.0/24"}}],
}


def told() -> bool:
    """Whether the controller, hub, ledger, API and join all get an address and login the controller has in a Secret."""
    lists = [word for path, value in LISTS.items() for word in ("--set-json", f"{path}={json.dumps(value)}")]
    with chart_refuses_redis.published() as chart:
        rendered = chart_refuses_redis.helm("template", "swarm", chart, "--set", ON, *lists)
    items = [item for item in rendered.stdout.split("\n---") if all(f"key: {key}" in item for key in HELD.values())]
    return rendered.returncode == 0 and {name for item in items for name in COMPONENT.findall(item)} == PARTS
