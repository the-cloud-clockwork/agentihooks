"""The chart with no value set runs the swarm on its bundled NATS and holds no Redis; one that names its store tells
every part that opens it the same address and login, and one that names a Redis is refused."""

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
LOGIN = "AGENTIHOOKS_BUS_CREDENTIALS"
SCOPED = "AGENTIHOOKS_BUS_SCOPED"
OTHERS = ["--set", "auth.enabled=true", "--set", "worker.enabled=true", "--set", "worker.replicas=1"]
OTHERS += ["--set", "worker.command={agentihooks}"]
SIGNER = ["--set", "hive.join.natsSigner.secretName=signer", "--set", "hive.join.natsSigner.trustedOperator=OA"]
FULL = f"{RELEASE}-agentihooks-swarm"
CLAIM, OLD_VOLUME = f"data-{FULL}-redis-0", "AGENTIHOOKS_SWARM_OLD_VOLUME"
TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount"
OPENERS = (
    f"Deployment {FULL}-controller wait",
    f"Deployment {FULL}-controller controller",
    f"Deployment {FULL}-hub hub",
    f"StatefulSet {FULL}-ledger ledger",
    f"Deployment {FULL}-api api",
    f"Deployment {FULL}-hive-join hive-join",
)


def in_secret(*names: str, path: str = "controller.secretEnv") -> list[str]:
    rows = [{"name": name, "secretName": "bus", "key": name} for name in names]
    return ["--set-json", f"{path}={json.dumps(rows)}"]


HELD_URL, HELD_LOGIN = {"name": "bus", "key": BUS_URL}, {"name": "bus", "key": LOGIN}
WORDS = json.dumps({STORE: "records", BUS: "nats"})
OUTSIDE = ["--set", "nats.enabled=false"]
BY_HAND: list[tuple[str, list[str], dict[str, Any]]] = [
    ("a store named in controller.env", ["--set-json", f"controller.env={json.dumps(OWN)}"], OWN),
    (
        "a store whose address and login are in a Secret",
        [*OUTSIDE, "--set-json", f"controller.env={WORDS}", *in_secret(BUS_URL, LOGIN)],
        {STORE: "records", BUS: "nats", BUS_URL: HELD_URL, LOGIN: HELD_LOGIN},
    ),
    (
        "a store whose address is left to envFromSecrets",
        ["--set-json", f"controller.env={WORDS}", "--set-json", 'envFromSecrets=["bus"]'],
        {STORE: "records", BUS: "nats"},
    ),
    (
        "an address in a Secret with no store word",
        [*OUTSIDE, *in_secret(BUS_URL)],
        {STORE: "records", BUS: "nats", BUS_URL: HELD_URL},
    ),
    (
        "the hub's address with its login in a Secret",
        [*OUTSIDE, "--set", f"hub.bus.url={OWN[BUS_URL]}", *in_secret(LOGIN)],
        {**OWN, LOGIN: HELD_LOGIN},
    ),
    (
        "an address and login in a Secret of every part",
        [*OUTSIDE, *in_secret(BUS_URL, LOGIN, path="secretEnv")],
        {STORE: "records", BUS: "nats", BUS_URL: HELD_URL, LOGIN: HELD_LOGIN},
    ),
]
HIVE_URL = "AGENTIHOOKS_HIVE_REDIS_URL"
ADDRESS, HELD = "redis://keys.example:6379/0", {"name": "keys", "key": "url"}
NAMED: list[tuple[str, str, Any]] = [
    ("redis.enabled", "redis.enabled", True),
    ("redis.url", "redis.url", ADDRESS),
    ("redis.existingSecret", "redis.existingSecret", HELD),
    ("redis.roles", "redis.roles", {"worker": HELD}),
    ("hive.join.memberRedisUrl", "hive.join.memberRedisUrl", ADDRESS),
    ("hive.join.redisSecret", "hive.join.redisSecret", HELD),
    ("stateBusCutover.enabled", "stateBusCutover.enabled", True),
    (REDIS_URL, "secretEnv", [{"name": REDIS_URL, "secretName": "keys", "key": "url"}]),
    (HIVE_URL, "hub.env", {HIVE_URL: ADDRESS}),
    ("REDIS_URL", "controller.secretEnv", [{"name": "REDIS_URL", "secretName": "keys", "key": "url"}]),
    (STORE, "controller.env", {STORE: "redis"}),
]
REFUSAL = ("release 2.17.1581", "scripts.inbox.records_move", "docs/getting-started/kubernetes-quick-start.md")
INERT = ["--set-json", 'redis={"enabled": false, "url": "", "existingSecret": {"name": ""}, "roles": {}}']
INERT += ["--set-json", 'stateBusCutover={"enabled": false, "buckets": ""}']
INERT += ["--set", "hive.join.memberRedisUrl=", "--set", "hive.join.redisSecret.name="]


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
    text = result.stdout.replace(CLAIM, "")
    found = [f"the default chart still says {line.strip()}" for line in text.splitlines() if "redis" in line]
    held = containers(result.stdout)
    if not held:
        found.append("no container of the default chart carries the swarm's settings")
    for name, rows in held.items():
        for key, value in DEFAULTS.items():
            wanted = [value] if key != CREATE or name == OPENERS[0] else []
            if (given := [row.get("value") for row in rows if row["name"] == key]) != wanted:
                found.append(f"{name} has {key} {given}, expected {wanted}")
    return found


def asks(text: str) -> dict[str, Any]:
    """What a render gives the old volume check: the claim each container is told, who mounts the token that asks, and
    the rules and accounts of the Role."""
    items = [item for item in yaml.safe_load_all(text) if item]
    named = [item for item in items if item["metadata"]["name"] == f"{FULL}-old-volume"]
    pods = [(item, ((item.get("spec") or {}).get("template") or {}).get("spec") or {}) for item in items]
    return {
        "told": {
            name: row["value"] for name, rows in containers(text).items() for row in rows if row["name"] == OLD_VOLUME
        },
        "mounts": [
            f"{item['kind']} {item['metadata']['name']} {each['name']}"
            for item, pod in pods
            for each in [*pod.get("initContainers", []), *pod.get("containers", [])]
            if any(mount["mountPath"] == TOKEN for mount in each.get("volumeMounts") or [])
        ],
        "rules": [rule for item in named if item["kind"] == "Role" for rule in item["rules"]],
        "accounts": [each["name"] for item in named if item["kind"] == "RoleBinding" for each in item["subjects"]],
    }


def old_volume_problems(chart: str) -> list[str]:
    """The one container that may open a fresh store asks for the old claim first, and only where it may open one."""
    rule = {"apiGroups": [""], "resources": ["persistentvolumeclaims"], "resourceNames": [CLAIM], "verbs": ["get"]}
    asking = {"told": {OPENERS[0]: f"apps/{CLAIM}"}, "mounts": [OPENERS[0]], "rules": [rule], "accounts": ["default"]}
    silent: dict[str, Any] = {"told": {}, "mounts": [], "rules": [], "accounts": []}
    cases = [
        ("the default chart", [], asking),
        ("every part on", EVERY, asking),
        ("an account of its own", ["--set", "controller.serviceAccountName=own"], {**asking, "accounts": ["own"]}),
        ("the check turned off", ["--set", "controller.oldVolumeCheck=false"], silent),
        ("a store named by hand", ["--set-json", f"controller.env={json.dumps(OWN)}"], silent),
        ("a hive alone", [*EVERY, "--set", "hiveOnly=true"], silent),
    ]
    found: list[str] = []
    for label, options, expected in cases:
        result = render(chart, "--namespace", "apps", *options)
        given = {} if result.returncode else asks(result.stdout)
        if given != expected:
            found.append(f"{label} asks {given}, expected {expected} {result.stderr.strip()}")
    return found


def store_settings(text: str) -> dict[str, dict[str, list[Any]]]:
    """What each swarm container is told of the store: every value or Secret key it gets under each name."""
    return {
        name: {
            key: [
                row["value"] if "value" in row else row["valueFrom"]["secretKeyRef"]
                for row in rows
                if row["name"] == key
            ]
            for key in (STORE, BUS, BUS_URL, LOGIN)
        }
        for name, rows in containers(text).items()
    }


def named_problems(chart: str) -> list[str]:
    found: list[str] = []
    for label, options, expected in BY_HAND:
        result = render(chart, *EVERY, *OTHERS, *options)
        if result.returncode:
            found.append(f"{label} does not render: {result.stderr.strip()}")
            continue
        told = store_settings(result.stdout)
        for part in OPENERS:
            for key in (STORE, BUS, BUS_URL, LOGIN):
                wanted = [expected[key]] if key in expected else []
                if (given := told.get(part, {}).get(key)) != wanted:
                    found.append(f"{label}: {part} has {key} {given}, expected {wanted}")
        join = containers(result.stdout).get(OPENERS[5], [])
        if (scoped := [row.get("value") for row in join if row["name"] == SCOPED]) != ["1"]:
            found.append(f"{label}: {OPENERS[5]} without a signer has {SCOPED} {scoped}, expected once 1")
        shared = any(option.startswith("secretEnv=") for option in options)
        for name in [] if shared else sorted(set(told) - set(OPENERS)):
            if any(isinstance(value, dict) for values in told[name].values() for value in values):
                found.append(f"{label}: {name} gets the login of the store and does not open it")
        if "controller.env" in " ".join(options) and f"name: {CREATE}" in result.stdout:
            found.append(f"{label}: a container may open a fresh store although the release names its own")
    return found


def loaded_problems(chart: str) -> list[str]:
    """Every part that opens the store loads envFromSecrets, but a join that signs its own login does not."""
    found: list[str] = []
    loads = ["--set-json", 'envFromSecrets=["bus"]']
    for options, parts in ((loads, set(OPENERS)), ([*loads, *SIGNER], set(OPENERS[:5]))):
        result = render(chart, *EVERY, *options)
        items = [item for item in yaml.safe_load_all(result.stdout) if item]
        pods = [(item, ((item.get("spec") or {}).get("template") or {}).get("spec") or {}) for item in items]
        holders = {
            f"{item['kind']} {item['metadata']['name']} {each['name']}"
            for item, pod in pods
            for each in [*pod.get("initContainers", []), *pod.get("containers", [])]
            if {"secretRef": {"name": "bus"}} in (each.get("envFrom") or [])
        }
        if holders & set(OPENERS) != parts:
            found.append(f"envFromSecrets reaches {sorted(holders)}, expected {sorted(parts)} {result.stderr.strip()}")
    return found


def own_address_problems(chart: str) -> list[str]:
    """A part with an address of its own never gets the login of another one, and a join that signs its own keeps it."""
    found: list[str] = []
    login = ["--set-json", f"controller.env={json.dumps(OWN)}", *in_secret(LOGIN)]
    elsewhere = "tls://other.example:4222"
    ledger, api, hub, join = OPENERS[3], OPENERS[4], OPENERS[2], OPENERS[5]
    env = json.dumps({"AGENTIHOOKS_SWARM_DATABASE_URL": "postgresql://ledger@db/ledger", BUS_URL: elsewhere})
    own: dict[str, list[Any]] = {STORE: ["records"], BUS: ["nats"], BUS_URL: [elsewhere], LOGIN: []}
    signed: dict[str, list[Any]] = {STORE: ["records"], BUS: [], BUS_URL: [], LOGIN: []}
    cases: list[tuple[list[str], tuple[str, ...], dict[str, list[Any]]]] = [
        (["--set-json", f"ledger.env={env}"], (ledger, api), own),
        (["--set", f"hub.bus.url={elsewhere}"], (hub,), own),
        (SIGNER, (join,), signed),
    ]
    for options, parts, expected in cases:
        result = render(chart, *EVERY, *login, *options)
        told = store_settings(result.stdout) if not result.returncode else {}
        found += [
            f"{part} beside a store named by hand has {told.get(part)}, expected {expected} {result.stderr.strip()}"
            for part in parts
            if told.get(part) != expected
        ]
    return found


def typed_login_problems(chart: str) -> list[str]:
    found: list[str] = []
    address, inline = "nats://swarm:typed-word@bus.example:4222", "-----BEGIN NATS USER JWT-----typed-word"
    typed = {"hub.bus.url": address, f"controller.env.{BUS_URL}": address, f"controller.env.{LOGIN}": inline}
    for path, value in typed.items():
        result = render(chart, *EVERY, "--set", f"{path}={value}")
        if not result.returncode or "keep it in a Secret and name that in controller.secretEnv" not in result.stderr:
            found.append(f"a login typed in {path} is not refused with the way to a Secret")
        if "typed-word" in result.stdout + result.stderr:
            found.append(f"the login typed in {path} is printed")
    return found


def redis_problems(chart: str) -> list[str]:
    found: list[str] = []
    for said, path, given in NAMED:
        for alone in ([], ["--set", "hiveOnly=true"]):
            result = render(chart, *EVERY, *alone, "--set-json", f"{path}={json.dumps(given)}")
            missing = [text for text in (f"{said} names a Redis", *REFUSAL) if text not in result.stderr]
            if not result.returncode or missing:
                found.append(f"{path} {alone} is not refused with {missing}: {result.stderr.strip()}")
    plain, inert = render(chart, *EVERY), render(chart, *EVERY, *INERT)
    if inert.returncode or inert.stdout != plain.stdout:
        found.append(f"settings that name no Redis change the render or are refused: {inert.stderr.strip()}")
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
    plain = [*default_problems(chart), *default_problems(chart, *EVERY), *old_volume_problems(chart)]
    named = [*named_problems(chart), *own_address_problems(chart), *typed_login_problems(chart)]
    return [*plain, *named, *loaded_problems(chart), *redis_problems(chart), *nats_problems(chart)]


if __name__ == "__main__":
    failures = problems(sys.argv[1])
    for line in failures:
        print(line, file=sys.stderr)
    if failures:
        sys.exit(1)
    print("the default chart runs every swarm container on its bundled NATS with no Redis")
