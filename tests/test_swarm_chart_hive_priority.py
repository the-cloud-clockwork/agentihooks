from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "agentihooks-swarm"
BLOCK = "      {{- with $workers.priorityClassName }}\n      priorityClassName: {{ . | quote }}\n      {{- end }}\n"


@pytest.mark.feature("hive-pods-take-optional-priority-class")
def test_only_the_hive_pod_spec_renders_the_optional_workers_priority_class() -> None:
    template = (CHART / "templates" / "worker-hive.yaml").read_text()
    hive_pod = template.split("kind: Deployment", 1)[1].split("containers:", 1)[0]
    others = [path for path in (CHART / "templates").rglob("*") if path.is_file() and path.name != "worker-hive.yaml"]

    assert yaml.safe_load((CHART / "values.yaml").read_text())["workers"].get("priorityClassName") == ""
    assert BLOCK in hive_pod
    assert template.count("priorityClassName") == 2
    assert [path.name for path in others if "workers.priorityClassName" in path.read_text()] == []
