"""The stream keeper renders only when streamKeeper.enabled says so and never in a hive: one pod on the chart image
that runs scripts.stream_keeper on settings from a config map, with the server binary of the bundled NATS release, a
rescue volume that stays, and its login and the file servers' token by reference. It only looks unless acts is set."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

NAME = "swarm-agentihooks-swarm-stream-keeper"
SERVERS = [
    {"name": f"nats-{number}", "monitor": f"http://nats-{number}:8222", "store": f"http://nats-{number}:8233"}
    for number in range(2)
]
LOGIN = {"name": "AGENTIHOOKS_BUS_CREDENTIALS", "secretName": "keeper", "key": "credentials"}
BARE = ["--set", "streamKeeper.enabled=true", "--set", "streamKeeper.leadOn=nats-1"]
SERVED = [*BARE, "--set-json", f"streamKeeper.servers={json.dumps(SERVERS)}"]
ON = [*SERVED, "--set", "streamKeeper.tokenSecret.name=keeper-files"]
ON += ["--set-json", f"streamKeeper.secretEnv={json.dumps([LOGIN])}"]
HIVE = ["--set", "hiveOnly=true", "--set", "nats.enabled=false", "--set", "workers.replicas=1"]
HIVE += ["--set", "workers.credentialSecret.name=member", "--set", "workers.credentialSecret.key=credential"]
SETTINGS = {
    "monitors": {one["name"]: one["monitor"] for one in SERVERS},
    "stores": {one["name"]: one["store"] for one in SERVERS},
    "streams": ["KV_swarm-records", "KV_swarm-login-records"],
    "rescue": "/rescue",
    "binary": "/server/nats-server",
    "token_file": "/var/run/keeper/token",
    "leaderless_s": 20,
    "lead_on": "nats-1",
    "look_only": True,
    "mends_history": False,
    "alert_url": "",
}
DRILL = "http://ntfy.test/anton-drill"
COMMAND = ["python", "-m", "scripts.stream_keeper", "/etc/keeper/settings.json"]
COPY = ["cp", "/usr/local/bin/nats-server", "/server/nats-server"]
MOUNTS = {"rescue": "/rescue", "server": "/server", "settings": "/etc/keeper", "token": "/var/run/keeper"}
TOKEN = {"secretName": "keeper-files", "items": [{"key": "token", "path": "token"}]}


def render(chart: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["helm", "template", "swarm", chart, *extra], capture_output=True, text=True)


def named(text: str, kind: str, name: str) -> dict[str, Any] | None:
    found = [d for d in yaml.safe_load_all(text) if d and d["kind"] == kind and d["metadata"]["name"] == name]
    return found[0] if found else None


def keepers(text: str) -> list[str]:
    return sorted(d["kind"] for d in yaml.safe_load_all(text) if d and d["metadata"]["name"] == NAME)


def pod_problems(chart: str, text: str) -> list[str]:
    held = named(text, "StatefulSet", NAME)
    ledger = named(text, "StatefulSet", "swarm-agentihooks-swarm-ledger")
    if held is None or ledger is None:
        return ["an enabled keeper renders no StatefulSet beside the ledger"]
    pinned = yaml.safe_load((Path(chart) / "Chart.yaml").read_text())["dependencies"][0]["version"]
    pod, claims = held["spec"]["template"]["spec"], held["spec"]["volumeClaimTemplates"]
    first, keeper = pod["initContainers"][0], pod["containers"][0]
    env = {row["name"]: row.get("value", row.get("valueFrom")) for row in keeper["env"]}
    login = {"secretKeyRef": {"name": "keeper", "key": "credentials"}}
    wanted: dict[str, Any] = {"AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://swarm-nats:4222"}
    wanted["AGENTIHOOKS_BUS_CREDENTIALS"] = login
    wanted["AGENTIHOOKS_KEEPER_MACHINE"] = {"fieldRef": {"fieldPath": "spec.nodeName"}}
    volumes = {one["name"]: one for one in pod["volumes"]}
    found = []
    if (held["spec"]["replicas"], len(pod["containers"])) != (1, 1):
        found.append("the keeper is not one pod with one container")
    if (first["image"], first["command"]) != (f"nats:{pinned}-alpine", COPY):
        found.append(f"the server binary comes from {first['image']} by {first['command']}, expected release {pinned}")
    if keeper["image"] != ledger["spec"]["template"]["spec"]["containers"][0]["image"]:
        found.append(f"the keeper runs {keeper['image']}, not the chart image")
    if keeper["command"] != COMMAND:
        found.append(f"the keeper runs {keeper['command']}, expected {COMMAND}")
    if env != wanted:
        found.append(f"the keeper's environment is {env}, expected {wanted}")
    if {one["name"]: one["mountPath"] for one in keeper["volumeMounts"]} != MOUNTS:
        found.append(f"the keeper mounts {keeper['volumeMounts']}, expected {MOUNTS}")
    if volumes.get("token", {}).get("secret") != TOKEN:
        found.append(f"the file servers' token is {volumes.get('token')}, expected the secret {TOKEN}")
    if [(one["metadata"]["name"], one["spec"]["resources"]["requests"]["storage"]) for one in claims] != [
        ("rescue", "20Gi")
    ]:
        found.append(f"the rescue volume is {claims}, expected one claim of 20Gi that stays with the pod")
    return found


def settings_of(text: str) -> tuple[dict[str, Any], str]:
    held, pod = named(text, "ConfigMap", NAME), named(text, "StatefulSet", NAME)
    if held is None or pod is None:
        return {}, ""
    marks = pod["spec"]["template"]["metadata"].get("annotations", {})
    return json.loads(held["data"]["settings.json"]), marks.get("checksum/settings", "")


def extra_setting_problems(chart: str) -> list[str]:
    """Whether the topic a release names for the keeper's alerts, and whether a release that asks to mend a history,
    reach its settings."""
    found = []
    told = render(chart, *ON, "--set", f"streamKeeper.alertUrl={DRILL}")
    if told.returncode or settings_of(told.stdout)[0] != {**SETTINGS, "alert_url": DRILL}:
        found.append(f"the topic a release names for the keeper's alerts does not reach its settings: {told.stderr}")
    mends = render(chart, *ON, "--set", "streamKeeper.mendsHistory=true")
    if mends.returncode or settings_of(mends.stdout)[0] != {**SETTINGS, "mends_history": True}:
        found.append(f"a release that asks to mend a history does not reach its settings: {mends.stderr}")
    return found


def problems(chart: str) -> list[str]:
    looking, acting = render(chart, *ON), render(chart, *ON, "--set", "streamKeeper.acts=true")
    if looking.returncode or acting.returncode:
        return [f"an enabled keeper fails to render: {looking.stderr.strip()} {acting.stderr.strip()}"]
    found = []
    plain = render(chart)
    if plain.returncode or keepers(plain.stdout):
        found.append(f"the default release renders the stream keeper or fails: {plain.stderr.strip()}")
    pinned = yaml.safe_load((Path(chart) / "Chart.yaml").read_text())["dependencies"][0]["version"]
    kind = yaml.safe_load((Path(chart) / "ci/kind-values.yaml").read_text())["streamKeeper"]["server"]["image"]
    if not kind.endswith(f"/nats:{pinned}-alpine"):
        found.append(f"the kind proof takes the server binary from {kind}, expected release {pinned}")
    if keepers(looking.stdout) != ["ConfigMap", "StatefulSet"]:
        found.append(f"an enabled keeper renders {keepers(looking.stdout)}, expected its settings and its pod")
    (looks, mark), (acts, other) = settings_of(looking.stdout), settings_of(acting.stdout)
    if looks != SETTINGS:
        found.append(f"the keeper's settings are {looks}, expected {SETTINGS}")
    if acts != {**SETTINGS, "look_only": False}:
        found.append(f"a keeper that acts reads {acts}, expected the same settings with look_only false")
    found += extra_setting_problems(chart)
    if not mark or mark == other:
        found.append("a change of the settings does not start the keeper's pod again")
    found += pod_problems(chart, looking.stdout)
    alone = render(chart, *ON, *HIVE)
    if alone.returncode or keepers(alone.stdout):
        found.append(f"a hive only release renders the keeper or fails: {alone.stderr.strip()}")
    for flags, key in ((BARE, "streamKeeper.servers"), (SERVED, "streamKeeper.tokenSecret.name")):
        refused = render(chart, *flags)
        if refused.returncode == 0 or key not in refused.stderr:
            found.append(f"a keeper without {key} renders instead of failing on it")
    return found


if __name__ == "__main__":
    failures = problems(sys.argv[1])
    for line in failures:
        print(line, file=sys.stderr)
    if failures:
        sys.exit(1)
    print(
        "the stream keeper renders only when enabled and outside a hive: one pod on the chart image with the server"
        " binary of the bundled NATS release, a rescue volume that stays, its login and the file servers' token by"
        " reference, and it only looks unless streamKeeper.acts is set"
    )
