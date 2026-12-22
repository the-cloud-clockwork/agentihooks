import json
import subprocess
from pathlib import Path
from typing import Any

import yaml

CHART = Path(__file__).resolve().parents[1] / "deploy/helm/agentihooks-swarm"
HOOK = "proof-agentihooks-swarm-state-copy"
CONTROLLER = "proof-agentihooks-swarm-controller"
SWITCH = "AGENTIHOOKS_STATE_BUS_BUCKETS"
CREDENTIALS = {"name": "AGENTIHOOKS_BUS_CREDENTIALS", "secretName": "hub", "key": "AGENTIHOOKS_BUS_CREDENTIALS"}
SECRET_ENV = [CREDENTIALS, {"name": "OTHER", "secretName": "hub", "key": "OTHER"}]
BASE = [
    "--set",
    "hive.join.enabled=true",
    "--set",
    "hive.join.tlsSecretName=join-tls",
    "--set",
    "hive.join.memberRedisUrl=rediss://redis.test:6379/0",
    "--set-json",
    'hive.join.ingressFrom=[{"ipBlock":{"cidr":"10.0.0.0/8"}}]',
    "--set",
    "redis.existingSecret.name=admin",
    "--set",
    "redis.existingSecret.key=url",
    "--set",
    "controller.env.AGENTIHOOKS_BUS=nats",
    "--set",
    "controller.env.AGENTIHOOKS_BUS_URL=tls://bus.test:4222",
    "--set",
    "controller.env.OTHER_SETTING=kept-out",
    "--set-json",
    f"controller.secretEnv={json.dumps(SECRET_ENV)}",
    "--set",
    "stateBusBuckets=hives",
]
CUTOVER = ["--set", "stateBusCutover.enabled=true", "--set", "stateBusCutover.buckets=routing\\, names\\,hives"]


def helm(*extra: str) -> subprocess.CompletedProcess[str]:
    command = ["helm", "template", "proof", str(CHART), "--namespace", "swarm", *BASE, *extra]
    return subprocess.run(command, capture_output=True, text=True)


def render(*extra: str) -> list[dict[str, Any]]:
    result = helm(*extra)
    assert result.returncode == 0, result.stderr
    return [item for item in yaml.safe_load_all(result.stdout) if item]


def refusal(*extra: str) -> str:
    result = helm(*extra)
    assert result.returncode != 0, "the render was not refused"
    return result.stderr


def containers(item: dict[str, Any]) -> list[dict[str, Any]]:
    spec = item.get("spec", {}).get("template", {}).get("spec", {})
    return [*spec.get("initContainers", []), *spec.get("containers", [])]


def switches(objects: list[dict[str, Any]]) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for item in objects:
        for container in containers(item):
            for entry in container.get("env", []):
                if entry["name"] == SWITCH:
                    found.setdefault(item["metadata"]["name"], set()).add(entry["value"])
    return found


def hook(objects: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {item["kind"]: item for item in objects if item["metadata"]["name"] == HOOK}


def test_a_cutover_left_off_renders_no_hook_and_the_plain_switch_list() -> None:
    objects = render("--set", "stateBusCutover.buckets=routing")

    assert hook(objects) == {}
    found = switches(objects)
    assert {f"{CONTROLLER}", "proof-agentihooks-swarm-hive-join"} <= set(found)
    assert all(values == {"hives"} for values in found.values()), found


def test_a_cutover_adds_its_buckets_once_to_every_workload_and_the_hook() -> None:
    objects = render(*CUTOVER)

    found = switches(objects)
    assert HOOK in found
    assert {f"{CONTROLLER}", "proof-agentihooks-swarm-hive-join", "proof-agentihooks-swarm-ledger"} <= set(found)
    assert all(values == {"hives,routing,names"} for values in found.values()), found


def test_the_hook_copies_before_the_sync_with_the_controller_login_and_reads_only_the_controller() -> None:
    objects = hook(render(*CUTOVER))

    assert sorted(objects) == ["Job", "Role", "RoleBinding", "ServiceAccount"]
    waves = {kind: item["metadata"]["annotations"] for kind, item in objects.items()}
    assert {kind: notes["argocd.argoproj.io/hook"] for kind, notes in waves.items()} == dict.fromkeys(
        objects, "PreSync"
    )
    assert {kind: notes["argocd.argoproj.io/sync-wave"] for kind, notes in waves.items()} == {
        "ServiceAccount": "-3",
        "Role": "-3",
        "RoleBinding": "-2",
        "Job": "-1",
    }
    assert {notes["argocd.argoproj.io/hook-delete-policy"] for notes in waves.values()} == {"BeforeHookCreation"}
    assert objects["Role"]["rules"] == [
        {"apiGroups": ["apps"], "resources": ["deployments"], "resourceNames": [CONTROLLER], "verbs": ["get"]}
    ]
    assert objects["RoleBinding"]["subjects"] == [{"kind": "ServiceAccount", "name": HOOK, "namespace": "swarm"}]
    pod = objects["Job"]["spec"]["template"]["spec"]
    assert pod["serviceAccountName"] == HOOK
    assert pod["automountServiceAccountToken"] is True
    assert pod["restartPolicy"] == "Never"
    (container,) = pod["containers"]
    assert container["command"] == ["agentihooks", "state-copy", "all", "--cutover", f"{CONTROLLER}/controller"]
    assert container["securityContext"] == {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}
    assert container["env"] == [
        {"name": SWITCH, "value": "hives,routing,names"},
        {"name": "AGENTIHOOKS_SWARM_REDIS_URL", "valueFrom": {"secretKeyRef": {"name": "admin", "key": "url"}}},
        {"name": "AGENTIHOOKS_BUS", "value": "nats"},
        {"name": "AGENTIHOOKS_BUS_URL", "value": "tls://bus.test:4222"},
        {"name": CREDENTIALS["name"], "valueFrom": {"secretKeyRef": {"name": "hub", "key": CREDENTIALS["key"]}}},
    ]
    assert container["resources"]["limits"] == {"memory": "1Gi"}


def test_a_hive_only_release_renders_no_hook_or_cutover_bucket() -> None:
    objects = render(
        *CUTOVER,
        "--set",
        "hiveOnly=true",
        "--set",
        "workers.replicas=0",
        "--set",
        "worker.enabled=true",
        "--set-json",
        'worker.command=["true"]',
    )

    assert hook(objects) == {}
    found = switches(objects)
    assert found, found
    assert all(values == {"hives"} for values in found.values()), found


def test_a_cutover_left_off_passes_a_messy_stateBusBuckets_through_unchanged() -> None:
    objects = render("--set", "stateBusBuckets=hives\\, hives\\,routing")

    found = switches(objects)
    assert found, found
    assert all(values == {"hives, hives,routing"} for values in found.values()), found


def test_the_hook_job_is_the_only_new_resource_allowed_the_administrator_redis_secret() -> None:
    import chart_redis

    assert HOOK.endswith(chart_redis.EXEMPT_ADMIN_SECRET_SUFFIXES)
    assert not CONTROLLER.endswith(chart_redis.EXEMPT_ADMIN_SECRET_SUFFIXES)


def test_a_cutover_without_buckets_an_admin_redis_or_the_controller_login_is_refused() -> None:
    assert "stateBusCutover.buckets names no bucket" in refusal(
        "--set", "stateBusCutover.enabled=true", "--set", "stateBusCutover.buckets= "
    )
    assert "stateBusCutover needs redis.existingSecret" in refusal(*CUTOVER, "--set", "redis.existingSecret.name=")
    assert "the copy signs in as the controller" in refusal(*CUTOVER, "--set-json", "controller.secretEnv=[]")
    assert "the copy signs in as the controller" in refusal(*CUTOVER, "--set", "controller.env.AGENTIHOOKS_BUS=memory")


def test_a_misspelt_write_both_store_and_a_store_that_stays_on_redis_are_refused_at_render() -> None:
    both = "AGENTIHOOKS_HIVE_WRITE_BOTH"
    objects = render(*CUTOVER, "--set", "hiveWriteBoth=hives\\, hive-credentials")
    listed = {
        item["metadata"]["name"]: entry["value"]
        for item in objects
        for container in containers(item)
        for entry in container.get("env", [])
        if entry["name"] == both
    }
    assert {HOOK, CONTROLLER, "proof-agentihooks-swarm-hive-join"} <= set(listed)
    assert set(listed.values()) == {"hives, hive-credentials"}
    assert "hiveWriteBoth cannot list hive-credential; known: hives, hive-credentials" in refusal(
        "--set", "hiveWriteBoth=hives\\,hive-credential"
    )
    for given in ("stateBusBuckets=hives\\,fencing", "stateBusCutover.buckets=counters"):
        assert "it stays on Redis" in refusal("--set", given)


def test_nats_leads_only_stores_written_to_both_whose_readers_are_on_nats() -> None:
    lead = ["--set", "hiveWriteLead=nats"]
    both = ["--set", "hiveWriteBoth=hives\\, hive-credentials"]
    objects = render(*lead, *both, "--set", "stateBusBuckets=hives\\,hive-credentials")
    led = {
        item["metadata"]["name"]: entry["value"]
        for item in objects
        for container in containers(item)
        for entry in container.get("env", [])
        if entry["name"] == "AGENTIHOOKS_HIVE_WRITE_LEAD"
    }
    assert {CONTROLLER, "proof-agentihooks-swarm-hive-join"} <= set(led)
    assert set(led.values()) == {"nats"}
    assert "hiveWriteLead cannot be redis" in refusal("--set", "hiveWriteLead=redis")
    assert "hiveWriteLead needs hiveWriteBoth" in refusal(*lead)
    assert "needs the readers of hive-credentials on NATS" in refusal(*lead, *both)


if __name__ == "__main__":
    test_a_cutover_left_off_renders_no_hook_and_the_plain_switch_list()
    test_a_cutover_adds_its_buckets_once_to_every_workload_and_the_hook()
    test_the_hook_copies_before_the_sync_with_the_controller_login_and_reads_only_the_controller()
    test_a_hive_only_release_renders_no_hook_or_cutover_bucket()
    test_a_cutover_left_off_passes_a_messy_stateBusBuckets_through_unchanged()
    test_the_hook_job_is_the_only_new_resource_allowed_the_administrator_redis_secret()
    test_a_cutover_without_buckets_an_admin_redis_or_the_controller_login_is_refused()
    test_a_misspelt_write_both_store_and_a_store_that_stays_on_redis_are_refused_at_render()
    test_nats_leads_only_stores_written_to_both_whose_readers_are_on_nats()
    print("The state cutover hook renders only when enabled, before the sync, with the controller login: passed")
