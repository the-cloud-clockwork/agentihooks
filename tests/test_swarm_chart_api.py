import importlib.util
import re
import sys
from pathlib import Path
from subprocess import CompletedProcess
from types import ModuleType

import pytest
import yaml

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy/helm/agentihooks-swarm"
SMOKE = CHART / "ci" / "kind-smoke.sh"


def test_api_values_default_disabled_with_its_own_resources_and_public_route() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    api = values["api"]

    assert api["enabled"] is False
    assert api["replicas"] == 2
    assert api["rollout"] == {"maxSurge": 0, "maxUnavailable": 1}
    assert api["podDisruptionBudget"] == {"enabled": True, "maxUnavailable": 1}
    assert api["port"] == 8766
    assert api["secretEnv"] == []
    assert api["publicRoute"]["host"] == ""
    assert "resources" in api
    assert "podDisruptionBudget" in api


def test_the_kind_proof_renders_the_api_service_before_any_cluster_starts() -> None:
    script = SMOKE.read_text()

    assert 'python3 tests/chart_api.py "$chart"' in script
    assert script.index("python3 tests/chart_api.py") < script.index("kind create cluster")


def test_api_deployment_mirrors_the_ledgers_env_and_settings() -> None:
    template = (CHART / "templates/api.yaml").read_text()

    assert "command: [python, -m, scripts.swarm_ledger.api_service, --serve]" in template
    own = "(list .Values.ledger.env .Values.ledger.secretEnv .Values.api.env .Values.api.secretEnv)"
    assert f'include "swarm.env" (dict "root" . "role" "ledger" "sets" {own})' in template
    assert 'include "swarm.secretKeyEnv" .Values.ledger.secretEnv' in template
    assert 'include "swarm.extraEnv" .Values.ledger.env' in template
    assert 'include "swarm.secretKeyEnv" .Values.api.secretEnv' in template
    assert 'include "swarm.extraEnv" .Values.api.env' in template
    assert 'value: "0.0.0.0"' in template
    assert "LEDGER_API_PORT" in template
    assert "SWARM_PUBLIC_URL" in template
    assert "SWARM_ALLOWED_HOSTS" in template


def test_api_fails_fast_without_the_shared_database() -> None:
    template = (CHART / "templates/api.yaml").read_text()
    guard = template.split("api.replicas must be at least 1", 1)[0]

    assert "api.enabled needs the shared database" in guard
    assert "AGENTIHOOKS_SWARM_DATABASE_URL" in guard


def test_api_service_exposes_a_named_http_port() -> None:
    template = (CHART / "templates/api.yaml").read_text()

    assert "kind: Service" in template
    assert "name: {{ $host }}" in template
    assert "- name: http" in template
    assert "targetPort: http" in template


def test_api_pod_disruption_budget_is_gated_on_its_own_setting() -> None:
    template = (CHART / "templates/api.yaml").read_text()

    assert "kind: PodDisruptionBudget" in template
    assert ".Values.api.podDisruptionBudget.enabled" in template


def test_api_ingressroute_matches_write_methods_at_high_priority() -> None:
    template = (CHART / "templates/api-ingressroute.yaml").read_text()

    assert "apiVersion: traefik.io/v1alpha1" in template
    assert "kind: IngressRoute" in template
    assert ".Values.api.enabled .Values.api.publicRoute.host" in template
    assert "Method(`POST`)" in template
    assert "Method(`PUT`)" in template
    assert "Method(`PATCH`)" in template
    assert "Method(`DELETE`)" in template
    assert "Method(`OPTIONS`)" in template
    assert "priority: {{ int .Values.api.publicRoute.priority }}" in template
    assert "serversTransport: {{ . }}" in template


def test_api_ingressroute_reaches_the_api_pods_over_https_when_the_ledger_serves_tls() -> None:
    template = (CHART / "templates/api-ingressroute.yaml").read_text()
    service = template.split("port: http", 1)[1].split("serversTransport", 1)[0]

    assert "{{- if .Values.ledger.tls.secretName }}\n          scheme: https\n          {{- end }}" in service


def test_hub_and_controller_get_the_ledgers_database_url() -> None:
    hub = (CHART / "templates/hub.yaml").read_text()
    controller = (CHART / "templates/controller.yaml").read_text()

    assert 'include "swarm.databaseEnv" (dict "root" . "env" $hub.env "secretEnv" $hub.secretEnv)' in hub
    assert (
        'include "swarm.databaseEnv" (dict "root" . "env" .Values.controller.env '
        '"secretEnv" .Values.controller.secretEnv)'
    ) in controller


@pytest.mark.feature("hive-admission-cpu-reservation-floor")
def test_worker_hive_publishes_its_own_cpu_request_through_the_downward_api() -> None:
    from scripts.hive import headroom

    worker_hive = (CHART / "templates/worker-hive.yaml").read_text()
    assert (
        f"            - name: {headroom.CPU_REQUEST_ENV}\n"
        "              valueFrom:\n"
        "                resourceFieldRef:\n"
        "                  containerName: worker-hive\n"
        "                  resource: requests.cpu\n"
        "                  divisor: 1m\n"
    ) in worker_hive


def test_worker_gets_the_database_url_and_worker_hive_skips_it_with_a_settings_secret() -> None:
    worker = (CHART / "templates/worker.yaml").read_text()
    worker_hive = (CHART / "templates/worker-hive.yaml").read_text()

    assert 'include "swarm.databaseEnv" (dict "root" . "env" .Values.worker.env' in worker
    assert 'include "swarm.databaseEnv"' in worker_hive
    assert "$workers.envFromSecrets" in worker_hive.split('include "swarm.databaseEnv"', 1)[1].split("\n", 1)[0]


def test_database_env_helper_never_duplicates_a_components_own_entry() -> None:
    helpers = (CHART / "templates/_helpers.tpl").read_text()

    assert '{{- define "swarm.databaseEnv" -}}' in helpers
    assert 'hasKey $env "AGENTIHOOKS_SWARM_DATABASE_URL"' in helpers
    assert 'has "AGENTIHOOKS_SWARM_DATABASE_URL" $ownNames' in helpers


def _database_url_holders() -> list[str]:
    """Return the first name part of every chart template whose container gets the shared database URL."""
    holders: set[str] = set()
    for template in (CHART / "templates").glob("*.yaml"):
        text = template.read_text()
        if 'include "swarm.databaseEnv"' in text or ".Values.ledger.secretEnv" in text:
            holders.add(template.stem.split("-", 1)[0])
    return sorted(holders)


def _unnamed_holders(text: str) -> list[str]:
    """Return the database URL holders the text never names as a word outside a path segment."""
    return [holder for holder in _database_url_holders() if not re.search(rf"(?<![\w/]){holder}\b", text)]


def _ledger_secret_env_note() -> str:
    """Return the comment lines directly above the ledger's secretEnv value, lower cased and joined."""
    lines = (CHART / "values.yaml").read_text().splitlines()
    start = lines.index("ledger:")
    end = lines.index("  secretEnv: []", start)
    note: list[str] = []
    for line in reversed(lines[start:end]):
        if not line.startswith("  #"):
            break
        note.insert(0, line)
    return " ".join(note).lower()


@pytest.mark.feature("chart-docs-name-every-database-url-holder")
def test_database_url_holders_are_read_from_the_templates() -> None:
    assert _database_url_holders() == ["api", "controller", "hub", "ledger", "worker"]


@pytest.mark.feature("chart-docs-name-every-database-url-holder")
def test_ledger_secret_env_note_names_every_service_that_gets_the_database_url() -> None:
    note = _ledger_secret_env_note()

    assert "database url" in note
    assert _unnamed_holders(note) == []


@pytest.mark.feature("chart-docs-name-every-database-url-holder")
def test_service_split_names_every_holder_wherever_it_names_an_only_holder() -> None:
    text = (CHART.parents[2] / "docs/reference/service-split.md").read_text()
    blocks = [
        block.lower()
        for block in re.split(r"\n(?=- |\n)", text)
        if "AGENTIHOOKS_SWARM_DATABASE_URL" in block and re.search(r"\b(only|sole|solely)\b", block)
    ]

    assert len(blocks) == 2
    assert [_unnamed_holders(block) for block in blocks] == [[], []]


def test_api_network_policy_admits_the_same_sources_as_the_ledger() -> None:
    template = (CHART / "templates/networkpolicy.yaml").read_text()
    documents = template.split("\n---\n")
    section = next(doc for doc in documents if "{{ $fullname }}-api\n" in doc)

    assert "networkPolicy.ingressFrom" in section
    assert "port: http" in section


def _load_chart_checker(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.feature("api-private-ledger-home")
@pytest.mark.parametrize("missing_database", [False, True])
def test_api_mirrors_the_database_but_not_the_ledgers_private_home(
    monkeypatch: pytest.MonkeyPatch, missing_database: bool
) -> None:
    dependency = _load_chart_checker("chart_ledger_rollout")
    monkeypatch.setitem(sys.modules, "chart_ledger_rollout", dependency)
    chart_api = _load_chart_checker("chart_api")
    database = {"name": "AGENTIHOOKS_SWARM_DATABASE_URL", "value": "postgresql://ledger"}
    server_rows = [database, {"name": "AGENTIHOOKS_HOME", "value": "/run/agentihooks"}]
    api_rows = [*chart_api.API_ROWS, *([] if missing_database else [database])]
    selector = {"matchLabels": {"role": "api"}}
    docs = [
        {
            "kind": "Deployment",
            "metadata": {"name": chart_api.API},
            "spec": {
                "selector": selector,
                "template": {"spec": {"containers": [{"env": api_rows}]}},
            },
        },
        {
            "kind": "StatefulSet",
            "metadata": {"name": chart_api.LEDGER},
            "spec": {"template": {"spec": {"containers": [{"env": server_rows}]}}},
        },
        *[
            {
                "kind": "NetworkPolicy",
                "metadata": {"name": name},
                "spec": {"podSelector": selector, "ingress": []},
            }
            for name in [chart_api.API, chart_api.LEDGER]
        ],
    ]

    def rendered(*args: str) -> CompletedProcess[str]:
        return CompletedProcess(args, 0, yaml.safe_dump_all(docs), "")

    monkeypatch.setattr(chart_api, "render", rendered)
    found = chart_api.mirror_problems("chart")

    if missing_database:
        assert any("AGENTIHOOKS_SWARM_DATABASE_URL" in problem for problem in found)
    else:
        assert found == []


@pytest.mark.feature("api-single-replica-rollout")
@pytest.mark.parametrize(
    ("replicas", "strategy", "accepted"),
    [
        (1, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}, True),
        (2, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}, True),
        (3, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}, True),
        (1, None, False),
        (2, None, False),
        (3, None, False),
        (1, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}}, False),
        (2, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 0}}, False),
        (1, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 1, "maxUnavailable": 1}}, False),
        (1, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 0}}, False),
        (1, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": "0", "maxUnavailable": 1}}, False),
        (1, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": "1"}}, False),
        (1, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": False, "maxUnavailable": 1}}, False),
        (1, {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": True}}, False),
        (1, {"type": "Recreate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}, False),
    ],
)
def test_api_rollout_checker_accepts_only_the_replica_policy(
    monkeypatch: pytest.MonkeyPatch, replicas: int, strategy: dict | None, accepted: bool
) -> None:
    monkeypatch.setitem(sys.modules, "chart_ledger_rollout", _load_chart_checker("chart_ledger_rollout"))
    checker = _load_chart_checker("chart_api")
    spec: dict = {"replicas": replicas}
    if strategy is not None:
        spec["strategy"] = strategy
    assert (checker.rollout_spec_problems("api", spec) == []) is accepted


@pytest.mark.feature("api-single-replica-rollout")
def test_api_rollout_checker_rejects_an_explicit_null_multi_replica_strategy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "chart_ledger_rollout", _load_chart_checker("chart_ledger_rollout"))
    checker = _load_chart_checker("chart_api")
    assert checker.rollout_spec_problems("api", {"replicas": 2, "strategy": None})


@pytest.mark.feature("api-single-replica-rollout")
@pytest.mark.parametrize("fault", ["none", "render", "missing", "replicas", "strategy"])
def test_api_rollout_checker_renders_every_replica_branch_and_reports_faults(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    monkeypatch.setitem(sys.modules, "chart_ledger_rollout", _load_chart_checker("chart_ledger_rollout"))
    checker = _load_chart_checker("chart_api")
    calls = []

    def rendered(chart: str, *args: str) -> CompletedProcess[str]:
        assert chart == "chart"
        replicas = int(args[-1].split("=")[1])
        calls.append(replicas)
        assert args[:-2] == tuple(checker.ENABLED)
        spec: dict = {"replicas": 4 if fault == "replicas" else replicas}
        if fault != "strategy":
            spec["strategy"] = {"type": "RollingUpdate", "rollingUpdate": {"maxSurge": 0, "maxUnavailable": 1}}
        docs = [{"kind": "Deployment", "metadata": {"name": checker.API}, "spec": spec}]
        return CompletedProcess(
            [],
            1 if fault == "render" else 0,
            "" if fault == "missing" else yaml.safe_dump_all(docs),
            "render fault",
        )

    monkeypatch.setattr(checker, "render", rendered)
    found = checker.rollout_problems("chart")
    assert calls == [1, 2, 3]
    assert (found == []) is (fault == "none")
    if fault == "render":
        assert len(found) == 3 and all("render fault" in problem for problem in found)
    if fault == "missing":
        assert len(found) == 3 and all("no Deployment" in problem for problem in found)
    if fault == "replicas":
        assert any("renders 4 replicas" in problem for problem in found)
