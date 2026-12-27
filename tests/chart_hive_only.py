import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import yaml

WORKERS = ["--set", "workers.replicas=1", "--set", "workers.credentialSecret.name=member"]
WORKERS += ["--set", "workers.credentialSecret.key=credential"]
SECRET = '[{"name": "member", "data": [{"secretKey": "credential", "remoteRef": {"key": "k8s/h", "property": "c"}}]}]'
HIVE = [
    ("ConfigMap", "-worktrees"),
    ("Deployment", "-worker-hive"),
    ("ExternalSecret", "member"),
]
SWARM = [("Deployment", "-controller"), ("StatefulSet", "-ledger"), ("NetworkPolicy", "")]
PRIORITY = "hive-first"
ALONE = ["--set", "hiveOnly=true", "--set", "nats.enabled=false", "--set", "workers.rollout.enabled=true"]
ALONE += ["--set", "workers.node=node-one", "--set", "hiveStorage.default.homes=/homes"]
TWO = '[{"name": "two", "credentialSecret": {"name": "two", "key": "credential"}}]'
FULL = ["--set-json", f"workers.hives={TWO}", "--set", "worker.enabled=true", "--set", "worker.replicas=1"]
FULL += ["--set-json", 'worker.command=["agentihooks"]']
OWN = '[{"name": "two", "credentialSecret": {"name": "two", "key": "credential"}}, '
OWN += '{"name": "three", "credentialSecret": {"name": "three", "key": "credential"}, "priorityClassName": "hive-own"}]'
CONTROL_PODS = {
    ("StatefulSet", "-ledger"): "ledger",
    ("Deployment", "-controller"): "controller",
    ("Deployment", "-hub"): "hub",
    ("Deployment", "-api"): "api",
    ("Deployment", "-github-webhook"): "githubWebhook",
    ("Deployment", "-hive-join"): "hive.join",
    ("StatefulSet", "-stream-keeper"): "streamKeeper",
}
ENABLED = ["--set", "hub.enabled=true", "--set", "api.enabled=true", "--set", "githubWebhook.enabled=true"]
ENABLED += ["--set-json", 'ledger.env={"AGENTIHOOKS_SWARM_DATABASE_URL": "postgresql://ledger@db/ledger"}']
ENABLED += ["--set", "githubWebhook.secretName=webhook", "--set", "hive.join.enabled=true"]
ENABLED += ["--set", "hive.join.tlsSecretName=join-tls"]
ENABLED += ["--set-json", 'hive.join.ingressFrom=[{"ipBlock": {"cidr": "10.0.0.0/24"}}]']
ENABLED += ["--set", "streamKeeper.enabled=true", "--set", "streamKeeper.tokenSecret.name=keeper-files"]
ENABLED += ["--set-json", 'streamKeeper.servers=[{"name": "n", "monitor": "http://n:8222", "store": "http://n:8233"}]']


def documents(chart: str, *extra: str) -> list[dict]:
    argv = ["helm", "template", "hive", chart, *WORKERS, "--set-json", f"externalSecrets={SECRET}", *extra]
    text = subprocess.run(argv, capture_output=True, text=True, check=True).stdout
    return [d for d in yaml.safe_load_all(text) if d]


def render(chart: str, *extra: str) -> list[tuple[str, str]]:
    return [(d["kind"], d["metadata"]["name"]) for d in documents(chart, *extra)]


def matches(found: list[tuple[str, str]], kind: str, suffix: str) -> bool:
    return any(k == kind and name.endswith(suffix) for k, name in found)


def example_problems(chart: str) -> list[str]:
    example = Path(chart) / "examples/hive-only.yaml"
    values = yaml.safe_load(example.read_text())
    rendered = subprocess.run(
        ["helm", "template", "invited", chart, "-f", str(example)],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    documents = [item for item in yaml.safe_load_all(rendered) if item]
    if sorted(item["kind"] for item in documents) != ["ConfigMap", "Deployment"]:
        return ["the hive only invite example must render only its worker and configuration"]
    pod = next(item for item in documents if item["kind"] == "Deployment")["spec"]["template"]["spec"]
    worker = pod["containers"][0]
    env = {item["name"]: item.get("value") for item in worker["env"]}
    secret = next(item["secret"] for item in pod["volumes"] if item["name"] == "join")
    mounted = next(item for item in worker["volumeMounts"] if item["name"] == "join")
    expected = values["workers"]["credentialSecret"]
    if (
        secret["secretName"],
        secret["items"],
        env["HIVE_CREDENTIAL_FILE"],
        mounted["mountPath"],
        mounted["readOnly"],
    ) != (
        expected["name"],
        [{"key": expected["key"], "path": "credential"}],
        "/run/hive-join/credential",
        "/run/hive-join",
        True,
    ):
        return ["the hive only example must mount the same invite into worker enrollment"]
    if env["HIVE_NAME"] != "invited":
        return ["the worker hive must carry its Helm release name as HIVE_NAME"]
    return []


def pod_spec(document: dict) -> dict:
    spec = document.get("spec") or {}
    if document["kind"] == "Pod":
        return spec
    return (spec.get("template") or {}).get("spec") or {}


def hives(rendered: list[dict]) -> list[dict]:
    return [d for d in rendered if d["kind"] == "Deployment" and "-worker-hive" in d["metadata"]["name"]]


def without_priority(document: dict, strip: bool) -> dict:
    if not strip:
        return document
    unclassed = deepcopy(document)
    pod_spec(unclassed).pop("priorityClassName", None)
    return unclassed


def unset_problems(path: str, rendered: list[dict]) -> list[str]:
    return [
        f"the {path} release names a priority class on {d['kind']} {d['metadata']['name']} with none set"
        for d in rendered
        if "priorityClassName" in pod_spec(d)
    ]


def priority_problems(chart: str) -> list[str]:
    paths = {"hive only": (1, ALONE), "default": (2, ["-f", f"{chart}/ci/kind-workers.yaml", *FULL])}
    found = []
    for path, (count, extra) in paths.items():
        unset = documents(chart, *extra)
        found += unset_problems(path, unset)
        configured = documents(chart, *extra, "--set", f"workers.priorityClassName={PRIORITY}")
        classed = hives(configured)
        if len(classed) != count:
            found.append(f"the {path} release renders {len(classed)} hives, expected {count}")
        found += [
            f"the {path} release hive {hive['metadata']['name']} lacks workers.priorityClassName"
            for hive in classed
            if pod_spec(hive).get("priorityClassName") != PRIORITY
        ]
        if [without_priority(d, bool(hives([d]))) for d in configured] != unset:
            found.append(f"workers.priorityClassName changes more than the hive pod priority in the {path} release")
    return found


def entry_problems(chart: str) -> list[str]:
    rendered = documents(chart, "--set", f"workers.priorityClassName={PRIORITY}", "--set-json", f"workers.hives={OWN}")
    found = {
        d["metadata"]["name"].rsplit("-worker-hive", 1)[1]: pod_spec(d).get("priorityClassName")
        for d in hives(rendered)
    }
    expected = {"": PRIORITY, "-two": PRIORITY, "-three": "hive-own"}
    return [] if found == expected else [f"workers.hives entries carry priority classes {found}, expected {expected}"]


def control_component(document: dict) -> str:
    kind, name = document["kind"], document["metadata"]["name"]
    return next((key for (wanted, suffix), key in CONTROL_PODS.items() if kind == wanted and name.endswith(suffix)), "")


def control_problems(chart: str) -> list[str]:
    expected = {key: f"{suffix[1:]}-first" for (_, suffix), key in CONTROL_PODS.items()}
    classes = [arg for key, name in expected.items() for arg in ("--set", f"{key}.priorityClassName={name}")]
    extra = ["-f", f"{chart}/ci/kind-workers.yaml", *ENABLED]
    unset = documents(chart, *extra)
    configured = documents(chart, *extra, *classes)
    found = unset_problems("control", unset)
    if not any(d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-pod-policy") for d in configured):
        found.append("the control release renders no controller runtime worker pod policy to compare")
    carried = {control_component(d): pod_spec(d).get("priorityClassName") for d in configured if control_component(d)}
    if carried != expected:
        found.append(f"control pods carry priority classes {carried}, expected {expected}")
    if [without_priority(d, bool(control_component(d))) for d in configured] != unset:
        found.append("a control priorityClassName changes more than its own pod priority")
    return found


def problems(chart: str) -> list[str]:
    alone = render(
        chart,
        *("--set", "hiveOnly=true", "--set", "nats.enabled=false"),
        *("--set", "hive.join.enabled=true", "--set", "ingress.enabled=true"),
    )
    found = [
        f"a hive only release renders no {kind} {suffix}" for kind, suffix in HIVE if not matches(alone, kind, suffix)
    ]
    extra = [item for item in alone if not any(item[0] == kind and item[1].endswith(suffix) for kind, suffix in HIVE)]
    found += [f"a hive only release renders {kind} {name}" for kind, name in extra]
    swarm = render(chart)
    found += [
        f"the default release lost its {kind} {suffix}" for kind, suffix in SWARM if not matches(swarm, kind, suffix)
    ]
    return found + example_problems(chart) + priority_problems(chart) + entry_problems(chart) + control_problems(chart)


if __name__ == "__main__":
    failures = problems(sys.argv[1])
    for line in failures:
        print(line, file=sys.stderr)
    if failures:
        sys.exit(1)
    print(
        "a hive only release renders only the worker hive; the default release keeps the swarm; "
        "workers.priorityClassName reaches only the hive pods; each control priorityClassName reaches only its own pod"
    )
