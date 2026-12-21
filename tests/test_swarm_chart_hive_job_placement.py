from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "deploy" / "helm" / "agentihooks-swarm" / "templates"
HELPER = 'include "swarm.hivePlacement"'


@pytest.mark.feature("hive-jobs-land-on-their-hive-worker-node")
def test_every_hive_job_takes_the_hive_worker_node_placement_through_one_helper() -> None:
    hive = (TEMPLATES / "worker-hive.yaml").read_text()
    rollout = (TEMPLATES / "hive-rollout.yaml").read_text()
    proof = (ROOT / "tests" / "chart_hive_rollout.py").read_text()
    smoke = (TEMPLATES.parent / "ci" / "kind-smoke.sh").read_text()
    workflow = (ROOT / ".github" / "workflows" / "semgrep.yml").read_text()

    assert '{{- define "swarm.hivePlacement" -}}' in (TEMPLATES / "_helpers.tpl").read_text()
    assert hive.count(HELPER) == 2
    assert hive.count(f'{HELPER} (dict "workers" $workers "nodeOnly" true)') == hive.count("kind: Job") == 1
    assert rollout.count(f'{HELPER} (dict "workers" $placed "nodeOnly" true)') == rollout.count("kind: Job") == 1
    for template in (hive, rollout):
        assert "$workers.nodeSelector" not in template
        assert "$workers.affinity" not in template
        assert "$workers.tolerations" not in template
    assert "    test_every_hive_job_lands_on_its_hive_worker_node()\n" in proof
    assert "python3 tests/chart_hive_rollout.py" in smoke
    assert "run: python tests/chart_hive_rollout.py\n" in workflow
