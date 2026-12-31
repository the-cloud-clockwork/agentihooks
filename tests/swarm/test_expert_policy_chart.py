from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit
CHART = Path(__file__).resolve().parents[2] / "deploy/helm/agentihooks-swarm"


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_all_workloads_share_the_chart_expert_environment_policy() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert values["experts"] == {"agentCap": 2, "effortMax": "high"}
    helpers = (CHART / "templates/_helpers.tpl").read_text()
    policy = helpers.split('{{- define "swarm.expertEnv" -}}', 1)[1].split("{{- end -}}", 1)[0]
    assert "AGENTIHOOKS_EXPERT_AGENT_CAP" in policy and ".Values.experts.agentCap" in policy
    assert "AGENTIHOOKS_EXPERT_EFFORT_MAX" in policy and ".Values.experts.effortMax" in policy
    common = helpers.split('{{- define "swarm.env" -}}', 1)[1].split('{{- define "', 1)[0]
    assert 'include "swarm.expertEnv"' in common
    for workload in ("controller", "hub"):
        assert 'include "swarm.env"' in (CHART / f"templates/{workload}.yaml").read_text()
    for workload in ("worker-hive", "hive-herdr"):
        assert 'include "swarm.expertEnv"' in (CHART / f"templates/{workload}.yaml").read_text()
