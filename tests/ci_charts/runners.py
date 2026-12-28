"""What the runner chart adds to GitHub's own chart: a network rule, a quota and the refusal of outside jobs."""

import ipaddress
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

CHART = Path(__file__).resolve().parents[2] / "deploy/helm/agentihooks-ci-runners"
EXAMPLES = sorted((CHART / "examples").glob("*.yaml"))
Objects = dict[tuple[str, str], dict[str, Any]]


def helm(example: Path, *settings: str) -> subprocess.CompletedProcess[str]:
    """Render the chart with one of its examples and the given --set values."""
    command = ["helm", "template", "own-set", str(CHART), "-f", str(example), "--namespace", "ci-runners"]
    command += [part for setting in settings for part in ("--set", setting)]
    return subprocess.run(command, capture_output=True, text=True, check=False)


def render(example: Path, *settings: str) -> Objects:
    """Return the rendered objects by kind and name."""
    done = helm(example, *settings)
    assert done.returncode == 0, done.stderr
    return {(doc["kind"], doc["metadata"]["name"]): doc for doc in yaml.safe_load_all(done.stdout) if doc}


def given(example: Path) -> dict[str, Any]:
    return yaml.safe_load(example.read_text())


def scale_set(example: Path) -> str:
    return given(example)["gha-runner-scale-set"]["runnerScaleSetName"]


def only(objects: Objects, kind: str) -> dict[str, Any]:
    [found] = [doc for (known, _), doc in objects.items() if known == kind]
    return found


def test_githubs_chart_is_the_file_whose_checksum_is_recorded() -> None:
    subprocess.run(["sha256sum", "-c", "deps.sha256"], cwd=CHART, check=True, capture_output=True)
    [need] = yaml.safe_load((CHART / "Chart.yaml").read_text())["dependencies"]
    assert (CHART / "deps.sha256").read_text().split()[1:] == [f"charts/{need['name']}-{need['version']}.tgz"]


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda path: path.stem)
def test_a_set_reaches_only_dns_and_public_web_ports_and_nothing_reaches_it(example: Path) -> None:
    policy = only(render(example), "NetworkPolicy")
    name = scale_set(example)
    assert policy["metadata"]["name"] == f"{name}-egress"
    spec = policy["spec"]
    assert spec["podSelector"] == {"matchLabels": {"actions.github.com/scale-set-name": name}}
    assert spec["policyTypes"] == ["Ingress", "Egress"]
    assert "ingress" not in spec
    dns, web = spec["egress"]
    assert dns["ports"] == [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]
    [resolver] = dns["to"]
    assert resolver["podSelector"] == {"matchLabels": {"k8s-app": "kube-dns"}}
    assert resolver["namespaceSelector"] == {"matchLabels": {"kubernetes.io/metadata.name": "kube-system"}}
    assert web["ports"] == [{"protocol": "TCP", "port": 80}, {"protocol": "TCP", "port": 443}]
    [public] = web["to"]
    assert public["ipBlock"]["cidr"] == "0.0.0.0/0"
    denied = [ipaddress.ip_network(cidr) for cidr in public["ipBlock"]["except"]]
    for address in ("10.42.0.1", "10.43.0.1", "100.64.0.1", "169.254.169.254", "172.16.0.1", "192.168.1.1"):
        assert any(ipaddress.ip_address(address) in network for network in denied), address


def test_an_empty_port_list_fails_the_render_instead_of_opening_every_port() -> None:
    done = helm(EXAMPLES[0], "egress.ports=null")
    assert done.returncode != 0
    assert "egress.ports must list at least one port" in done.stderr


def test_a_set_without_a_name_of_its_own_is_guarded_under_its_release_name() -> None:
    objects = render(EXAMPLES[0], "gha-runner-scale-set.runnerScaleSetName=null")
    assert ("NetworkPolicy", "own-set-egress") in objects
    assert ("AutoscalingRunnerSet", "own-set") in objects


def test_the_shared_objects_come_from_the_release_that_creates_them_only() -> None:
    example = CHART / "examples/small.yaml"
    objects = render(example)
    quota = only(objects, "ResourceQuota")
    assert quota["metadata"]["name"] == "ci-runners"
    assert quota["spec"]["hard"] == given(example)["resourceQuota"]["hard"]
    script = only(objects, "ConfigMap")
    assert script["metadata"]["name"] == "refuse-outside"
    assert script["data"] == {"refuse-outside.sh": (CHART / "files/refuse-outside.sh").read_text()}
    second = render(example, "refuseOutside.create=false", "resourceQuota.create=false", "egress.enabled=false")
    assert not {"ConfigMap", "ResourceQuota", "NetworkPolicy"} & {kind for kind, _ in second}
    assert second["AutoscalingRunnerSet", "ci-small"] == objects["AutoscalingRunnerSet", "ci-small"]


def test_a_quota_without_a_limit_fails_the_render() -> None:
    done = helm(CHART / "examples/small.yaml", "resourceQuota.hard=null")
    assert done.returncode != 0
    assert "resourceQuota.hard must name at least one limit" in done.stderr


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda path: path.stem)
def test_an_example_runs_the_refusal_before_every_job_and_holds_no_cluster_token(example: Path) -> None:
    spec = only(render(example), "AutoscalingRunnerSet")["spec"]["template"]["spec"]
    assert spec["automountServiceAccountToken"] is False
    [runner] = [container for container in spec["containers"] if container["name"] == "runner"]
    hook = Path({entry["name"]: entry.get("value") for entry in runner["env"]}["ACTIONS_RUNNER_HOOK_JOB_STARTED"])
    [mount] = [entry for entry in runner["volumeMounts"] if entry["name"] == "refuse-outside"]
    assert hook == Path(mount["mountPath"]) / "refuse-outside.sh"
    assert mount["readOnly"] is True
    assert {"name": "refuse-outside", "configMap": {"name": "refuse-outside"}} in spec["volumes"]
