import re
import subprocess
import sys
from pathlib import Path

import yaml

BASE = ["--set", "workers.replicas=1", "--set", "workers.credentialSecret.name=member"]
BASE += ["--set", "workers.credentialSecret.key=credential"]
HOST = {
    "workers": {
        "homeVolume": {"emptyDir": None, "hostPath": {"path": "/mnt/data/hive", "type": "Directory"}},
        "nodeSelector": {"kubernetes.io/hostname": "data-node"},
        "tolerations": [{"key": "dedicated", "operator": "Exists", "effect": "NoSchedule"}],
        "maxAgents": 1,
        "drainSeconds": 120,
        "worktreeMinFreeGb": 70,
        "worktreeMaxPerRepo": 40,
        "worktreeStaleDays": 3,
        "memoryPerAgentMi": {"request": 512, "limit": 2048},
    }
}


def hive(text: str) -> dict:
    [found] = [
        d
        for d in yaml.safe_load_all(text)
        if d and d["kind"] == "Deployment" and d["metadata"]["name"].endswith("worker-hive")
    ]
    [settings] = [
        d["data"]
        for d in yaml.safe_load_all(text)
        if d and d["kind"] == "ConfigMap" and d["metadata"]["name"].endswith("-worktrees")
    ]
    found["worktrees"] = settings
    return found


def worktree_problems(deployment: dict, workers: dict | None) -> list[str]:
    limits = workers or {}
    expected = {
        "WT_MIN_FREE_GB": str(limits.get("worktreeMinFreeGb", 50)),
        "WT_MAX_PER_REPO": str(limits.get("worktreeMaxPerRepo", 60)),
        "WT_STALE_DAYS": str(limits.get("worktreeStaleDays", 7)),
    }
    found = (
        [] if deployment["worktrees"] == expected else [f"worktrees are {deployment['worktrees']}, expected {expected}"]
    )
    container = deployment["spec"]["template"]["spec"]["containers"][0]
    sources = [item["configMapRef"]["name"] for item in container.get("envFrom", []) if "configMapRef" in item]
    if not any(name.endswith("-worktrees") for name in sources):
        found.append("the hive does not take its environment from the worktrees ConfigMap")
    return found


def problems(deployment: dict, workers: dict | None) -> list[str]:
    spec = deployment["spec"]["template"]["spec"]
    home = next(v for v in spec["volumes"] if v["name"] == "home")
    strategy = deployment["spec"].get("strategy", {}).get("type")
    found = worktree_problems(deployment, workers)
    if workers is None:
        if home != {"name": "home", "emptyDir": {}}:
            found.append(f"the default home volume is {home}, expected an emptyDir")
        if strategy is not None or "nodeSelector" in spec or "affinity" in spec or "tolerations" in spec:
            found.append("the default hive is pinned or rolls out by Recreate")
        return found
    if home != {"name": "home", "hostPath": workers["homeVolume"]["hostPath"]}:
        found.append(f"the home volume is {home}, expected the hostPath of workers.homeVolume")
    if strategy != "Recreate":
        found.append(f"a hive with a host home rolls out by {strategy}, expected Recreate")
    drain = spec["containers"][0].get("lifecycle", {}).get("preStop", {}).get("exec", {}).get("command")
    logged = f"agentihooks hive drain --wait {workers['drainSeconds']} >>/proc/1/fd/1 2>&1"
    if drain != ["sh", "-c", logged]:
        found.append(f"a Recreate hive stops with preStop {drain}, expected a drain of its agents")
    if spec.get("terminationGracePeriodSeconds") != workers["drainSeconds"] + 30:
        found.append(f"the hive grace period {spec.get('terminationGracePeriodSeconds')} does not cover its drain")
    if spec.get("nodeSelector") != workers["nodeSelector"]:
        found.append("the hive does not take workers.nodeSelector")
    if spec.get("tolerations") != workers["tolerations"]:
        found.append("the hive does not take workers.tolerations")
    memory = spec["containers"][0]["resources"]["requests"]["memory"]
    if memory != "512Mi":
        found.append(f"one agent at 512 MiB requests {memory}")
    return found


def render(chart: str, values: str | None) -> dict:
    extra = ["-f", "-"] if values else []
    result = subprocess.run(
        ["helm", "template", "fixture", chart, *BASE, *extra],
        input=values,
        capture_output=True,
        text=True,
        check=True,
    )
    return hive(result.stdout)


HIVES = {
    "workers": {
        "replicas": 1,
        "hiveUrl": "https://join.example:8770",
        "homeVolume": HOST["workers"]["homeVolume"],
        "nodeSelector": HOST["workers"]["nodeSelector"],
        "maxAgents": 1,
        "hives": [
            {
                "name": "pool-1",
                "hiveUrl": "https://pool.example:8770",
                "maxAgents": 3,
                "credentialSecret": {"name": "member-pool-1", "key": "credential"},
                "homeVolume": {"emptyDir": {}},
                "nodeSelector": {"pool": "swarm"},
                "tolerations": [{"key": "pool", "operator": "Equal", "value": "swarm", "effect": "NoSchedule"}],
            },
            {
                "name": "pool-2",
                "credentialSecret": {"name": "member-pool-2", "key": "credential"},
                "homeVolume": {"emptyDir": {}},
            },
        ],
    }
}


def hive_pods(text: str) -> dict:
    documents = [d for d in yaml.safe_load_all(text) if d]
    return {
        d["metadata"]["name"].split("worker-hive", 1)[1]: d
        for d in documents
        if d["kind"] == "Deployment" and "-worker-hive" in d["metadata"]["name"]
    }


def hive_problems(name: str, deployment: dict, expected: dict) -> list[str]:
    spec = deployment["spec"]["template"]["spec"]
    container = spec["containers"][0]
    env = {e["name"]: e.get("value") for e in container["env"]}
    join = next(v for v in spec["volumes"] if v["name"] == "join")["secret"]["secretName"]
    home = next(v for v in spec["volumes"] if v["name"] == "home")
    component = deployment["spec"]["selector"]["matchLabels"]["app.kubernetes.io/component"]
    worktrees = [e["configMapRef"]["name"] for e in container["envFrom"] if "configMapRef" in e]
    found = []
    if component != f"worker-hive{name}":
        found.append(f"hive{name} selects component {component}")
    if join != expected["credential"]:
        found.append(f"hive{name} mounts credential {join}, expected {expected['credential']}")
    if env.get("AGENTIHOOKS_HIVE_URL") != expected["hiveUrl"]:
        found.append(f"hive{name} refreshes at {env.get('AGENTIHOOKS_HIVE_URL')}, expected {expected['hiveUrl']}")
    if env["HIVE_MAX_AGENTS"] != expected["agents"]:
        found.append(f"hive{name} runs {env['HIVE_MAX_AGENTS']} agents, expected {expected['agents']}")
    if container["resources"]["requests"]["memory"] != expected["memory"]:
        found.append(f"hive{name} requests {container['resources']['requests']['memory']}")
    if {k: v for k, v in home.items() if k != "name"} != expected["home"]:
        found.append(f"hive{name} home is {home}")
    if spec.get("nodeSelector") != expected["nodeSelector"]:
        found.append(f"hive{name} is placed by {spec.get('nodeSelector')}")
    if not any(w.endswith(f"-worktrees{name}") for w in worktrees):
        found.append(f"hive{name} does not read its own worktrees ConfigMap")
    return found


def hives_problems(chart: str) -> list[str]:
    result = subprocess.run(
        ["helm", "template", "fixture", chart, *BASE, "-f", "-"],
        input=yaml.safe_dump(HIVES),
        capture_output=True,
        text=True,
        check=True,
    )
    pods = hive_pods(result.stdout)
    host = HOST["workers"]
    expected = {
        "": {
            "credential": "member",
            "hiveUrl": "https://join.example:8770",
            "agents": "1",
            "memory": "700Mi",
            "home": {"hostPath": host["homeVolume"]["hostPath"]},
            "nodeSelector": host["nodeSelector"],
        },
        "-pool-1": {
            "credential": "member-pool-1",
            "hiveUrl": "https://pool.example:8770",
            "agents": "3",
            "memory": "2100Mi",
            "home": {"emptyDir": {}},
            "nodeSelector": {"pool": "swarm"},
        },
        "-pool-2": {
            "credential": "member-pool-2",
            "hiveUrl": "https://join.example:8770",
            "agents": "1",
            "memory": "700Mi",
            "home": {"emptyDir": {}},
            "nodeSelector": host["nodeSelector"],
        },
    }
    if sorted(pods) != sorted(expected):
        return [f"the chart rendered hives {sorted(pods)}, expected {sorted(expected)}"]
    found = [p for name, pod in pods.items() for p in hive_problems(name, pod, expected[name])]
    planted = yaml.safe_load(yaml.safe_dump(pods["-pool-1"]))
    planted["spec"]["template"]["spec"]["volumes"][0]["secret"]["secretName"] = "member"
    if not hive_problems("-pool-1", planted, expected["-pool-1"]):
        found.append("the check passed a hive that mounts the base credential")
    planted = yaml.safe_load(yaml.safe_dump(pods["-pool-2"]))
    home = next(v for v in planted["spec"]["template"]["spec"]["volumes"] if v["name"] == "home")
    home.pop("emptyDir")
    home["hostPath"] = host["homeVolume"]["hostPath"]
    if not hive_problems("-pool-2", planted, expected["-pool-2"]):
        found.append("the check passed a hive that shares the base home")
    shared = [{"name": "pool-1", "credentialSecret": {"name": "a", "key": "c"}}]
    refusals = {
        "needs its own credentialSecret": [{"name": "pool-1", "credentialSecret": {"name": "member", "key": "c"}}],
        "appears twice": [
            {"name": "pool-1", "credentialSecret": {"name": "a", "key": "c"}},
            {"name": "pool-1", "credentialSecret": {"name": "b", "key": "c"}},
        ],
        "lowercase DNS label": [{"name": "Pool_1", "credentialSecret": {"name": "a", "key": "c"}}],
        "sets replicas": [{"name": "pool-1", "replicas": 0, "credentialSecret": {"name": "a", "key": "c"}}],
    }
    cases = [({"hives": hives}, reason) for reason, hives in refusals.items()]
    cases.append(({"homeVolume": host["homeVolume"], "hives": shared}, "shares its home volume"))
    typed = [
        {"name": f"pool-{i}", "credentialSecret": {"name": f"m{i}", "key": "c"}, "homeVolume": {"hostPath": path}}
        for i, path in enumerate([{"path": "/a", "type": "Directory"}, {"path": "/a"}])
    ]
    cases.append(({"hives": typed}, "shares its home volume"))
    hosted = [
        {
            "name": "pool-1",
            "credentialSecret": {"name": "a", "key": "c"},
            "homeVolume": {"emptyDir": None, "hostPath": {"path": "/a", "type": "Directory"}},
        }
    ]
    rendered = subprocess.run(
        ["helm", "template", "fixture", chart, *BASE, "-f", "-"],
        input=yaml.safe_dump({"workers": {"hives": hosted}}),
        capture_output=True,
        text=True,
    )
    if rendered.returncode != 0:
        found.append(f"the chart refused a hive hostPath home beside emptyDir null: {rendered.stderr.strip()!r}")
    claimed = [
        {
            "name": f"pool-{i}",
            "credentialSecret": {"name": f"m{i}", "key": "c"},
            "homeVolume": {"emptyDir": None, "persistentVolumeClaim": {"claimName": f"home-{i}"}},
        }
        for i in (1, 2)
    ]
    rendered = subprocess.run(
        ["helm", "template", "fixture", chart, *BASE, "-f", "-"],
        input=yaml.safe_dump({"workers": {"hives": claimed}}),
        capture_output=True,
        text=True,
    )
    if rendered.returncode != 0:
        found.append(f"the chart refused hive claim homes beside emptyDir null: {rendered.stderr.strip()!r}")
    else:
        for i in (1, 2):
            pod = hive_pods(rendered.stdout)[f"-pool-{i}"]
            home = next(v for v in pod["spec"]["template"]["spec"]["volumes"] if v["name"] == "home")
            if home != {"name": "home", "persistentVolumeClaim": {"claimName": f"home-{i}"}}:
                found.append(f"hive-pool-{i} home is {home}, expected its claim")
            if pod["spec"].get("strategy", {}).get("type") != "Recreate":
                found.append(f"hive-pool-{i} with a claim home does not roll out by Recreate")
    cases.append(
        (
            {"hives": [{**h, "homeVolume": {"persistentVolumeClaim": {"claimName": "home"}}} for h in claimed]},
            "shares its home volume",
        )
    )
    for workers, reason in cases:
        refused = subprocess.run(
            ["helm", "template", "fixture", chart, *BASE, "-f", "-"],
            input=yaml.safe_dump({"workers": workers}),
            capture_output=True,
            text=True,
        )
        if refused.returncode == 0 or reason not in refused.stderr:
            found.append(f"the chart did not refuse hives that {reason}: {refused.stderr.strip()!r}")
    return found


STORAGE = {
    "hiveStorage": {
        "default": {"homes": "/var/lib/hive-homes"},
        "nodes": {
            "data-node": {
                "homes": "/mnt/data/hive/homes",
                "tmp": "/mnt/data/hive/tmp",
                "mount": {"path": "/mnt/data", "fsType": "xfs", "marker": "disk-id"},
            }
        },
        "homeFolders": {"hives": ["legacy-hive"], "nodeSelector": {"pool": "swarm"}},
    },
    "workers": {"node": "data-node", "nodeSelector": {"pool": "swarm"}},
}


def template(chart: str, values: dict) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["helm", "template", "fixture", chart, *BASE, "-f", "-"],
        input=yaml.safe_dump(values),
        capture_output=True,
        text=True,
    )


def storage_documents(text: str) -> dict:
    documents = [d for d in yaml.safe_load_all(text) if d]
    return {d["kind"]: d for d in documents if d["kind"] in {"Job", "DaemonSet"}} | {"Deployment": hive(text)}


def storage_problems(found_docs: dict) -> list[str]:
    spec = found_docs["Deployment"]["spec"]["template"]["spec"]
    volumes = {v["name"]: {k: x for k, x in v.items() if k != "name"} for v in spec["volumes"]}
    found = []
    if volumes["home"] != {"hostPath": {"path": "/mnt/data/hive/homes/fixture", "type": "Directory"}}:
        found.append(f"a hive on data-node has home {volumes['home']}, expected its folder under the node homes")
    if volumes["tmp"] != {"hostPath": {"path": "/mnt/data/hive/tmp/fixture", "type": "Directory"}}:
        found.append(f"a hive on data-node has tmp {volumes['tmp']}, expected its folder under the node tmp")
    if spec.get("nodeSelector") != {"kubernetes.io/hostname": "data-node", "pool": "swarm"}:
        found.append(f"a hive on data-node is placed by {spec.get('nodeSelector')}")
    if found_docs["Deployment"]["spec"].get("strategy", {}).get("type") != "Recreate":
        found.append("a hive with node storage does not roll out by Recreate")
    return found + folder_job_problems(found_docs.get("Job")) + home_folders_problems(found_docs.get("DaemonSet"))


def folder_job_problems(job: dict | None) -> list[str]:
    if job is None:
        return ["a hive with node storage renders no folder Job"]
    pod = job["spec"]["template"]["spec"]
    script = pod["containers"][0]["command"][-1]
    found = []
    if job["metadata"]["annotations"].get("helm.sh/hook") != "pre-install,pre-upgrade":
        found.append("the folder Job does not run before the hive installs or upgrades")
    if pod.get("nodeSelector") != {"kubernetes.io/hostname": "data-node", "pool": "swarm"}:
        found.append(f"the folder Job runs on {pod.get('nodeSelector')}, expected the hive placement on data-node")
    if pod["volumes"] != [{"name": "storage", "hostPath": {"path": "/mnt/data", "type": "Directory"}}]:
        found.append(f"the folder Job mounts {pod['volumes']}, expected the existing data mount")
    if '$3 == "xfs"' not in script or '[ -e "/storage/disk-id" ]' not in script or "exit 1" not in script:
        found.append("the folder Job does not refuse when the data disk, its filesystem and marker, is not mounted")
    if '"/storage/hive/homes/fixture" "/storage/hive/tmp/fixture"' not in script:
        found.append("the folder Job does not make the hive home and tmp folders")
    return found


def home_folders_problems(folders: dict | None) -> list[str]:
    if folders is None:
        return ["hiveStorage.homeFolders.hives renders no DaemonSet"]
    pod = folders["spec"]["template"]["spec"]
    excluded = pod.get("affinity", {}).get("nodeAffinity", {}).get("requiredDuringSchedulingIgnoredDuringExecution")
    found = []
    if excluded != {
        "nodeSelectorTerms": [
            {"matchExpressions": [{"key": "kubernetes.io/hostname", "operator": "NotIn", "values": ["data-node"]}]}
        ]
    }:
        found.append(f"the home folder DaemonSet can run on a node with its own storage: {excluded}")
    if pod["volumes"] != [{"name": "homes", "hostPath": {"path": "/var/lib/hive-homes", "type": "DirectoryOrCreate"}}]:
        found.append(f"the home folder DaemonSet mounts {pod['volumes']}, expected hiveStorage.default.homes")
    if "legacy-hive" not in pod["containers"][0]["command"][-1]:
        found.append("the home folder DaemonSet does not make the listed hive folders")
    return found


def node_storage_problems(chart: str) -> list[str]:
    rendered = template(chart, STORAGE)
    if rendered.returncode != 0:
        return [f"the chart refused node storage: {rendered.stderr.strip()!r}"]
    documents = storage_documents(rendered.stdout)
    found = storage_problems(documents)
    planted = yaml.safe_load(yaml.safe_dump(documents))
    volumes = planted["Deployment"]["spec"]["template"]["spec"]["volumes"]
    volumes[:] = [{"name": "tmp", "emptyDir": {}} if v["name"] == "tmp" else v for v in volumes]
    if not storage_problems(planted):
        found.append("the check passed a hive on data-node whose tmp is an emptyDir")
    planted = yaml.safe_load(yaml.safe_dump(documents))
    planted["DaemonSet"]["spec"]["template"]["spec"].pop("affinity")
    if not storage_problems(planted):
        found.append("the check passed a home folder DaemonSet that runs on data-node")
    default = template(chart, {"hiveStorage": STORAGE["hiveStorage"], "workers": {"node": "other-node"}})
    home = (
        next((v for v in hive(default.stdout)["spec"]["template"]["spec"]["volumes"] if v["name"] == "home"), None)
        if default.returncode == 0
        else None
    )
    if home != {"name": "home", "hostPath": {"path": "/var/lib/hive-homes/fixture", "type": "Directory"}}:
        found.append(f"a hive on a node with no entry has home {home}, expected its folder under default.homes")
    pooled = template(
        chart,
        {
            "hiveStorage": STORAGE["hiveStorage"],
            "workers": {
                **STORAGE["workers"],
                "hives": [{"name": "pool-1", "credentialSecret": {"name": "p", "key": "c"}}],
            },
        },
    )
    pool = hive_pods(pooled.stdout).get("-pool-1") if pooled.returncode == 0 else None
    home = pool and next(v for v in pool["spec"]["template"]["spec"]["volumes"] if v["name"] == "home")
    if home != {"name": "home", "hostPath": {"path": "/mnt/data/hive/homes/fixture_pool-1", "type": "Directory"}}:
        found.append(f"a workers.hives entry on data-node has home {home}, expected the release_name folder")
    nodes = STORAGE["hiveStorage"]["nodes"]
    refusals = {
        "has no homes": {"workers": {"node": "data-node"}},
        "is not under its mount": {
            "hiveStorage": {"nodes": {"data-node": {**nodes["data-node"], "tmp": "/var/tmp/hive"}}},
            "workers": {"node": "data-node"},
        },
        "without its fsType and marker": {
            "hiveStorage": {
                "nodes": {"data-node": {**nodes["data-node"], "mount": {"path": "/mnt/data", "fsType": "xfs"}}}
            },
            "workers": {"node": "data-node"},
        },
        "needs hiveStorage.default.homes": {"hiveStorage": {"homeFolders": {"hives": ["legacy-hive"]}}},
    }
    for reason, values in refusals.items():
        refused = template(chart, values)
        if refused.returncode == 0 or reason not in refused.stderr:
            found.append(f"the chart did not refuse storage that {reason}: {refused.stderr.strip()!r}")
    return found


ADMISSION = Path(__file__).resolve().parents[1] / "scripts/hive/admission.py"
SIZES = {
    "hive 003": (
        {"maxAgents": 87, "memoryPerAgentMi": {"request": 422, "limit": 918}},
        ("4500m", "14"),
        {"requests": {"cpu": "2250m", "memory": "18357Mi"}, "limits": {"cpu": "7", "memory": "39933Mi"}},
    ),
    "hive 005": (
        {"maxAgents": 16, "memoryPerAgentMi": {"request": 384, "limit": 1931}},
        ("15", 16),
        {"requests": {"cpu": "7500m", "memory": "3072Mi"}, "limits": {"cpu": "8", "memory": "15448Mi"}},
    ),
}


def agent_megabytes() -> int:
    """The memory the hive admission budget counts per agent, read from its source because this check runs without
    the package installed."""
    [found] = re.findall(r"^AGENT_MB = (\d+)$", ADMISSION.read_text(), re.M)
    return int(found)


def two_pods(chart: str, workers: dict) -> subprocess.CompletedProcess:
    placed = {**STORAGE["workers"], "members": 2, **workers}
    return template(chart, {"hiveStorage": STORAGE["hiveStorage"], "workers": placed})


def member_problems(documents: list[dict]) -> list[str]:
    name = "fixture-agentihooks-swarm-worker-hive"
    kinds = {d["kind"]: d for d in documents if d["metadata"]["name"] in (name, "fixture-agentihooks-swarm-storage")}
    if missing := {"StatefulSet", "Service", "PodDisruptionBudget", "Job"} - set(kinds):
        return [f"two members render no {', '.join(sorted(missing))}"]
    found = ["two members still render the Deployment"] if "Deployment" in kinds else []
    spec = kinds["StatefulSet"]["spec"]
    pod = spec["template"]["spec"]
    container = pod["containers"][0]
    labels = spec["selector"]["matchLabels"]
    shape = {key: spec.get(key) for key in ("replicas", "serviceName", "podManagementPolicy", "updateStrategy")}
    if shape != {
        "replicas": 2,
        "serviceName": kinds["Service"]["metadata"]["name"],
        "podManagementPolicy": "Parallel",
        "updateStrategy": {"type": "RollingUpdate"},
    }:
        found.append(f"the two pods update by {shape}")
    if kinds["Service"]["spec"] != {"clusterIP": "None", "selector": labels}:
        found.append(f"the pod names resolve through {kinds['Service']['spec']}")
    if kinds["PodDisruptionBudget"]["spec"] != {
        "minAvailable": 1,
        "unhealthyPodEvictionPolicy": "AlwaysAllow",
        "selector": {"matchLabels": labels},
    }:
        found.append(f"the disruption budget is {kinds['PodDisruptionBudget']['spec']}")
    if not labels.items() <= spec["template"]["metadata"]["labels"].items():
        found.append("the StatefulSet does not select its own pods")
    mounts = {m["name"]: m for m in container["volumeMounts"] if m["name"] in ("home", "tmp")}
    if any(m.get("subPathExpr") != "$(SWARM_HIVE_ID)" for m in mounts.values()):
        found.append(f"the two pods share a folder: {mounts}")
    volumes = {v["name"]: v.get("hostPath", {}).get("path") for v in pod["volumes"] if v["name"] in mounts}
    if volumes != {"home": "/mnt/data/hive/homes", "tmp": "/mnt/data/hive/tmp"}:
        found.append(f"the two pods keep their folders under {volumes}")
    folders = [f'"/storage/hive/{part}/{name}-{index}"' for part in ("homes", "tmp") for index in (0, 1)]
    script = kinds["Job"]["spec"]["template"]["spec"]["containers"][0]["command"][-1]
    if f"for folder in {' '.join(folders)}; do" not in script:
        found.append("the folder Job does not make a home and a tmp folder for each pod")
    env = {e["name"]: e.get("value") for e in container["env"]}
    if env.get("HIVE_MEMBERS") != "2" or env.get("HIVE_READY_FILE") != "/tmp/hive-ready":
        found.append(f"a pod of two does not know its hive's size or its ready marker: {sorted(env)}")
    if container.get("readinessProbe", {}).get("exec", {}).get("command", [])[-1:] != ["ready"]:
        found.append("a pod of two counts as ready before its first whole beat")
    return found


def size_problems(chart: str) -> list[str]:
    found = []
    for hive_name, (workers, (request, limit), expected) in SIZES.items():
        cpu = {"resources": {"requests": {"cpu": request}, "limits": {"cpu": limit}}}
        rendered = two_pods(chart, workers | cpu)
        if rendered.returncode != 0:
            found.append(f"the chart refused the sizes of {hive_name}: {rendered.stderr.strip()!r}")
            continue
        pod = next(
            (
                d
                for d in yaml.safe_load_all(rendered.stdout)
                if d and d["kind"] == "StatefulSet" and d["metadata"]["name"].endswith("-worker-hive")
            ),
            None,
        )
        if pod is None:
            found.append(f"two members of {hive_name} render no StatefulSet")
            continue
        container = pod["spec"]["template"]["spec"]["containers"][0]
        sizes = {side: {k: container["resources"][side][k] for k in ("cpu", "memory")} for side in expected}
        if sizes != expected:
            found.append(f"a pod of {hive_name} gets {sizes}, expected {expected}")
        env = {e["name"]: e.get("value") for e in container["env"]}
        if env["HIVE_MAX_AGENTS"] != str(workers["maxAgents"]):
            found.append(f"a pod of {hive_name} caps the hive at {env['HIVE_MAX_AGENTS']} agents")
    return found


def two_pod_problems(chart: str) -> list[str]:
    rendered = two_pods(chart, {})
    if rendered.returncode != 0:
        return [f"the chart refused two members: {rendered.stderr.strip()!r}"]
    documents = [d for d in yaml.safe_load_all(rendered.stdout) if d]
    found = member_problems(documents) + size_problems(chart)
    planted = yaml.safe_load(yaml.safe_dump(documents))
    for document in planted:
        if document["kind"] == "StatefulSet":
            for mount in document["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]:
                mount.pop("subPathExpr", None)
    if not member_problems(planted):
        found.append("the check passed two pods in one home")
    floating = template(chart, {"workers": {"members": 2}})
    if floating.returncode != 0:
        found.append(f"the chart refused two members with emptyDir homes: {floating.stderr.strip()!r}")
    elif "subPathExpr" in floating.stdout:
        found.append("two pods with an emptyDir home each mount a sub folder nobody makes")
    return found + admission_problems(chart) + two_pod_refusal_problems(chart)


def admission_problems(chart: str) -> list[str]:
    found = []
    megabytes = agent_megabytes()
    memory = {"request": 1, "limit": megabytes}
    if (exact := two_pods(chart, {"memoryPerAgentMi": memory})).returncode != 0:
        found.append(f"the chart refused the memory admission counts per agent: {exact.stderr.strip()!r}")
    if yaml.safe_load((Path(chart) / "values.yaml").read_text())["workers"]["memoryPerAgentMi"]["limit"] < megabytes:
        found.append("the default memory limit per agent is below what admission counts")
    return found


def two_pod_refusal_problems(chart: str) -> list[str]:
    found = []
    megabytes = agent_megabytes()
    refusals = {
        f"below the {megabytes} MiB the admission budget counts per agent": {
            "memoryPerAgentMi": {"request": 1, "limit": megabytes - 1}
        },
        "workers.members 2 needs workers.node or an emptyDir homeVolume": {
            "node": "",
            "homeVolume": HOST["workers"]["homeVolume"],
        },
        "must be a CPU quantity such as 4500m or 14": {"resources": {"limits": {"cpu": "14k"}}},
    }
    for reason, workers in refusals.items():
        refused = two_pods(chart, workers)
        if refused.returncode == 0 or reason not in refused.stderr:
            found.append(f"the chart did not refuse two members: {reason}: {refused.stderr.strip()!r}")
    long = subprocess.run(
        ["helm", "template", "a-release-name-long-enough-to-fail", chart, *BASE, "--set", "workers.members=2"],
        capture_output=True,
        text=True,
    )
    if long.returncode == 0 or "at most 52 characters" not in long.stderr:
        found.append("the chart did not refuse a StatefulSet name its pods cannot carry in a label")
    return found


def main(chart: str) -> list[str]:
    found = problems(render(chart, None), None)
    pinned = render(chart, yaml.safe_dump(HOST))
    found += problems(pinned, HOST["workers"])
    planted = yaml.safe_load(yaml.safe_dump(pinned))
    planted["spec"].pop("strategy", None)
    if not problems(planted, HOST["workers"]):
        found.append("the check passed a hive with no Recreate rollout")
    undrained = yaml.safe_load(yaml.safe_dump(pinned))
    undrained["spec"]["template"]["spec"]["containers"][0].pop("lifecycle", None)
    if not problems(undrained, HOST["workers"]):
        found.append("the check passed a hive that stops without draining its agents")
    planted["spec"]["template"]["spec"]["containers"][0].pop("envFrom", None)
    if not worktree_problems(planted, HOST["workers"]):
        found.append("the check passed a hive that ignores the worktrees ConfigMap")
    both = {"workers": {"homeVolume": {"hostPath": HOST["workers"]["homeVolume"]["hostPath"]}}}
    try:
        render(chart, yaml.safe_dump(both))
        found.append("the chart rendered a home volume with both an emptyDir and a hostPath")
    except subprocess.CalledProcessError as refused:
        if "exactly one volume source" not in refused.stderr:
            found.append(f"the chart refused two home sources with {refused.stderr.strip()!r}")
    return found + hives_problems(chart) + node_storage_problems(chart) + two_pod_problems(chart)


if __name__ == "__main__":
    found = main(sys.argv[1])
    for problem in found:
        print(problem, file=sys.stderr)
    if found:
        sys.exit(1)
    print("the chart rendered the hive home volume and placement")
