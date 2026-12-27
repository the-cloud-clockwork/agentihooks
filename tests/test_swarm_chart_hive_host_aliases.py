from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "agentihooks-swarm"
BLOCK = "      {{- with $workers.hostAliases }}\n      hostAliases:\n        {{- toYaml . | nindent 8 }}\n      {{- end }}\n"


@pytest.mark.feature("hive-pods-take-fixed-host-entries")
def test_only_the_hive_pod_spec_renders_the_optional_workers_host_aliases() -> None:
    template = (CHART / "templates" / "worker-hive.yaml").read_text()
    hive_pod = template.split("kind: Deployment", 1)[1].split("containers:", 1)[0]
    others = [path for path in (CHART / "templates").rglob("*") if path.is_file() and path.name != "worker-hive.yaml"]

    assert yaml.safe_load((CHART / "values.yaml").read_text())["workers"].get("hostAliases") == []
    assert BLOCK in hive_pod
    assert template.count("hostAliases") == 2
    assert [path.name for path in others if "hostAliases" in path.read_text()] == []
