from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy/helm/agentihooks-swarm"


@pytest.mark.feature("hive-dotted-names-whole-first")
def test_hive_dns_options_keep_cluster_search_and_fixed_host_entries() -> None:
    template = (CHART / "templates/worker-hive.yaml").read_text()
    pod = template.split("kind: Deployment", 1)[1].split("containers:", 1)[0]
    block = pod.split("      dnsConfig:\n", 1)[1].split("      {{-", 1)[0]
    assert yaml.safe_load(block) == {"options": [{"name": "ndots", "value": "1"}]}
    assert template.count("dnsConfig:") == 1
    assert "dnsPolicy:" not in template
    assert "      {{- with $workers.hostAliases }}\n      hostAliases:" in pod
