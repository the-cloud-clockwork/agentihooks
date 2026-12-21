from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "agentihooks-swarm"
RENDERED = '- name: AGENTIHOOKS_STATE_BUS_BUCKETS\n  value: {{ include "swarm.stateBusBuckets" . | quote }}\n'
PLAIN = '{{- else -}}\n{{- .Values.stateBusBuckets | default "" -}}\n{{- end -}}\n{{- end -}}'


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_every_swarm_env_workload_and_hive_join_render_the_one_state_bus_buckets_value() -> None:
    values = yaml.safe_load((CHART / "values.yaml").read_text())
    helpers = (CHART / "templates" / "_helpers.tpl").read_text()
    swarm_env = helpers.split('{{- define "swarm.env" -}}', 1)[1].split("{{- end -}}", 1)[0]
    buckets = helpers.split('{{- define "swarm.stateBusBuckets" -}}', 1)[1].split('{{- define "', 1)[0]
    join = (CHART / "templates" / "hive-join.yaml").read_text()

    assert values["stateBusBuckets"] == ""
    assert values["hive"]["join"]["stateAdminMembers"] == []
    assert buckets.rstrip().endswith(PLAIN)
    assert RENDERED in swarm_env
    assert "\n".join(f"            {line}" for line in RENDERED.splitlines()) in join
    assert "AGENTIHOOKS_HIVE_STATE_ADMIN_MEMBERS" in join
    for workload in ("hub", "controller", "api", "ledger"):
        assert 'include "swarm.env"' in (CHART / "templates" / f"{workload}.yaml").read_text()
