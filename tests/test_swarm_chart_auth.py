from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "agentihooks-swarm"


def test_the_auth_service_is_off_by_default_and_keeps_legacy_credentials():
    values = yaml.safe_load((CHART / "values.yaml").read_text())["auth"]

    assert values["enabled"] is False
    assert (values["replicas"], values["port"], values["legacy"]) == (2, 8768, "on")
    assert values["resources"]["requests"]["cpu"] == "20m"
    assert values["resources"]["limits"]["memory"] == "256Mi"


def test_the_auth_template_runs_the_auth_service_beside_its_service_outside_a_hive():
    template = (CHART / "templates" / "auth.yaml").read_text()

    assert template.startswith("{{- if and .Values.auth.enabled (not .Values.hiveOnly) }}")
    assert "command: [python, -m, scripts.auth, serve, --host, 0.0.0.0, --port, {{ $auth.port | quote }}]" in template
    assert "- name: AGENTIHOOKS_AUTH_LEGACY\n              value: {{ $auth.legacy | quote }}" in template
    assert '{{- include "swarm.secretKeyEnv" $auth.secretEnv | nindent 12 }}' in template
    assert template.count("path: /healthz") == 2
    assert "kind: Service" in template
    assert template.count('(dict "root" . "component" "auth")') == 2


@pytest.mark.feature("hive-readonly-cluster-access")
def test_the_cluster_reader_is_optional_and_preserves_automatic_token_isolation() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    assert values["clusterAccess"]["enabled"] is False
    assert "automountServiceAccountToken: false" in (CHART / "templates/_helpers.tpl").read_text()
    template = (CHART / "templates/worker-hive.yaml").read_text()
    assert "KUBECONFIG" in template
    assert "/run/hive-cluster/config" in template
    assert "ARGOCD_SERVER" in template
    assert "ARGOCD_AUTH_TOKEN" in template
    assert "name: cluster-access" in template
    env, _, volumes = (part.split("{{- end }}")[0] for part in template.split("clusterAccess.enabled")[1:])
    assert "optional: true" in env
    assert "optional: true" in volumes


@pytest.mark.feature("hive-readonly-cluster-access")
def test_the_cluster_credentials_are_external_secret_references() -> None:
    template = (CHART / "templates/externalsecrets.yaml").read_text()
    assert "clusterAccess.enabled" in template
    assert "tokenFile: /run/hive-cluster/token" in template
    assert "certificate-authority: /run/hive-cluster/ca.crt" in template
    assert "property: token" in template
    assert "property: ca.crt" in template
    assert "property: argocd-token" in template
    reader, argocd = template.split("clusterAccess.enabled")[1].split(
        "{{ .Values.clusterAccess.secretName }}-argocd", 1
    )
    assert "argocd-token" not in reader
    assert "property: argocd-token" in argocd
