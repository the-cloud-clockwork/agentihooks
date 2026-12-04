from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "agentihooks-swarm"
CONTROL = {
    "ledger.yaml": ("StatefulSet", ".Values.ledger", ("ledger",)),
    "controller.yaml": ("Deployment", ".Values.controller", ("controller",)),
    "hub.yaml": ("Deployment", "$hub", ("hub",)),
    "api.yaml": ("Deployment", ".Values.api", ("api",)),
    "redis.yaml": ("StatefulSet", ".Values.redis", ("redis",)),
    "github-webhook.yaml": ("Deployment", "$receiver", ("githubWebhook",)),
    "hive-join.yaml": ("Deployment", "$join", ("hive", "join")),
}


def block(source: str) -> str:
    return (
        f"      {{{{- with {source}.priorityClassName }}}}\n"
        "      priorityClassName: {{ . | quote }}\n"
        "      {{- end }}\n"
    )


def section(values: dict, keys: tuple[str, ...]) -> dict:
    for key in keys:
        values = values[key]
    return values


@pytest.mark.feature("control-pods-take-optional-priority-class")
def test_each_control_pod_spec_renders_only_its_own_optional_priority_class() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    found = {}
    for name, (kind, source, keys) in CONTROL.items():
        template = (CHART / "templates" / name).read_text()
        pod = template.split(f"kind: {kind}", 1)[1].split("containers:", 1)[0]
        default = section(values, keys).get("priorityClassName")
        found[name] = (block(source) in pod, template.count("priorityClassName"), default)

    assert found == {name: (True, 2, "") for name in CONTROL}
