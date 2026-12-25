import subprocess
from pathlib import Path
from typing import Any

import yaml

CHART = Path(__file__).resolve().parents[1] / "deploy/helm/agentihooks-swarm"
CONTROLLER = "proof-agentihooks-swarm-controller"
JOIN = "proof-agentihooks-swarm-hive-join"
LEDGER = "proof-agentihooks-swarm-ledger"
SWITCH = "AGENTIHOOKS_STATE_BUS_BUCKETS"
BASE = [
    "--set",
    "hive.join.enabled=true",
    "--set",
    "hive.join.tlsSecretName=join-tls",
    "--set-json",
    'hive.join.ingressFrom=[{"ipBlock":{"cidr":"10.0.0.0/8"}}]',
    "--set",
    "stateBusBuckets=hives",
]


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


def settings(objects: list[dict[str, Any]], name: str) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {}
    for item in objects:
        pod = item.get("spec", {}).get("template", {}).get("spec", {})
        for container in [*pod.get("initContainers", []), *pod.get("containers", [])]:
            for entry in container.get("env", []):
                if entry["name"] == name:
                    found.setdefault(item["metadata"]["name"], set()).add(entry["value"])
    return found


def test_the_bucket_list_reaches_every_workload_as_it_is_written() -> None:
    for given in ("hives", "hives, hives,routing"):
        found = settings(render("--set", "stateBusBuckets=" + given.replace(",", "\\,")), SWITCH)
        assert {CONTROLLER, JOIN, LEDGER} <= set(found)
        assert all(values == {given} for values in found.values()), found


def test_a_hive_only_release_carries_the_plain_bucket_list() -> None:
    alone = ["--set", "hiveOnly=true", "--set", "workers.replicas=0", "--set", "worker.enabled=true"]
    found = settings(render(*alone, "--set-json", 'worker.command=["true"]'), SWITCH)
    assert found
    assert all(values == {"hives"} for values in found.values()), found


def test_a_misspelt_write_both_store_and_a_store_that_never_moves_are_refused_at_render() -> None:
    listed = settings(render("--set", "hiveWriteBoth=hives\\, hive-credentials"), "AGENTIHOOKS_HIVE_WRITE_BOTH")
    assert {CONTROLLER, JOIN} <= set(listed)
    assert all(values == {"hives, hive-credentials"} for values in listed.values()), listed
    assert "hiveWriteBoth cannot list hive-credential; known: hives, hive-credentials" in refusal(
        "--set", "hiveWriteBoth=hives\\,hive-credential"
    )
    for given in ("fencing", "counters"):
        assert f"stateBusBuckets cannot list {given}" in refusal("--set", f"stateBusBuckets=hives\\, {given}")


def test_nats_leads_only_stores_written_to_both_whose_readers_are_on_nats() -> None:
    lead = ["--set", "hiveWriteLead=nats"]
    both = ["--set", "hiveWriteBoth=hives\\, hive-credentials"]
    objects = render(*lead, *both, "--set", "stateBusBuckets=hives\\,hive-credentials")
    led = settings(objects, "AGENTIHOOKS_HIVE_WRITE_LEAD")
    assert {CONTROLLER, JOIN} <= set(led)
    assert all(values == {"nats"} for values in led.values()), led
    assert "hiveWriteLead cannot be redis" in refusal("--set", "hiveWriteLead=redis")
    assert "hiveWriteLead needs hiveWriteBoth" in refusal(*lead)
    assert "needs the readers of hive-credentials on NATS" in refusal(*lead, *both)


if __name__ == "__main__":
    test_the_bucket_list_reaches_every_workload_as_it_is_written()
    test_a_hive_only_release_carries_the_plain_bucket_list()
    test_a_misspelt_write_both_store_and_a_store_that_never_moves_are_refused_at_render()
    test_nats_leads_only_stores_written_to_both_whose_readers_are_on_nats()
    print("The fleet state lists reach every workload and wrong lists are refused: passed")
