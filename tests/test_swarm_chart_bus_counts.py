"""The chart hands a worker hive the file its request counts go to, and names none unless it is asked."""

import pytest
import yaml

from scripts.init_agent import _swarm_exports
from tests.chart_hive_capabilities import render

CHART = "deploy/helm/agentihooks-swarm"
NAME = "AGENTIHOOKS_BUS_COUNTS"


def _handed(values: dict[str, object]) -> str | None:
    rendered = render(CHART, values)
    assert rendered.returncode == 0, rendered.stderr
    [pod] = [
        item["spec"]["template"]["spec"]
        for item in yaml.safe_load_all(rendered.stdout)
        if item and item["kind"] == "Deployment" and item["metadata"]["name"].endswith("-worker-hive")
    ]
    [hive] = [item for item in pod["containers"] if item["name"] == "worker-hive"]
    return {item["name"]: item.get("value") for item in hive["env"]}.get(NAME)


@pytest.mark.feature("bus-request-counts")
def test_a_hive_counts_its_requests_only_when_its_values_name_a_file() -> None:
    assert _handed({}) is None
    assert _handed({"workers": {"busCounts": "/tmp/bus-counts.jsonl"}}) == "/tmp/bus-counts.jsonl"


@pytest.mark.feature("bus-request-counts")
def test_an_agent_counts_into_the_file_of_the_hive_that_starts_it() -> None:
    assert f"export {NAME}=/tmp/counts\n" in _swarm_exports({"AGENTIHOOKS_SWARM": "some", NAME: "/tmp/counts"})
    assert NAME not in _swarm_exports({"AGENTIHOOKS_SWARM": "some"})
