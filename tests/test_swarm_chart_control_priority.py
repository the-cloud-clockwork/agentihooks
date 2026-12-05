import re
from pathlib import Path

import pytest
import yaml

from tests.chart_hive_only import CONTROL_PODS

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "agentihooks-swarm"
BLOCK = re.compile(
    r"\n      \{\{- with (\S+)\.priorityClassName \}\}\n"
    r"      priorityClassName: \{\{ \. \| quote \}\}\n"
    r"      \{\{- end \}\}\n"
)


def values_path(template: str, source: str) -> str:
    if source.startswith(".Values."):
        return source.removeprefix(".Values.")
    bound = re.search(rf"\{{\{{- {re.escape(source)} := \.Values\.(\S+) \}}\}}", template)
    return bound.group(1) if bound else ""


def section(values: dict, key: str) -> dict:
    for part in key.split("."):
        values = values[part]
    return values


@pytest.mark.feature("control-pods-take-optional-priority-class")
def test_each_control_pod_spec_renders_only_its_own_optional_priority_class() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    root = CHART / "templates"
    templates = {path.relative_to(root).as_posix(): path.read_text() for path in root.rglob("*") if path.is_file()}
    found = {}
    for (kind, suffix), key in CONTROL_PODS.items():
        template = templates[f"{suffix[1:]}.yaml"]
        pod = template.split(f"kind: {kind}", 1)[1].split("containers:", 1)[0]
        read = [values_path(template, source) for source in BLOCK.findall(pod)]
        found[key] = (read, template.count("priorityClassName"), section(values, key).get("priorityClassName"))
    named = sorted(name for name, text in templates.items() if "priorityClassName" in text)

    assert found == {key: ([key], 2, "") for key in CONTROL_PODS.values()}
    assert named == sorted([*(f"{suffix[1:]}.yaml" for _, suffix in CONTROL_PODS), "worker-hive.yaml"])
