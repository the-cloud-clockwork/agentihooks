from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "deploy" / "helm" / "agentihooks-swarm" / "templates"
STARTUP = (
    "          startupProbe:\n"
    "            tcpSocket:\n"
    "              port: join\n"
    "            periodSeconds: 5\n"
    "            failureThreshold: 17280\n"
)


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_the_pods_of_the_chart_wait_for_the_swarms_records_without_a_restart() -> None:
    controller = (TEMPLATES / "controller.yaml").read_text()
    join = (TEMPLATES / "hive-join.yaml").read_text()
    start = (ROOT / "deploy" / "worker" / "start.sh").read_text()

    assert "            - python\n            - -m\n            - scripts.swarm.gate_wait\n" in controller
    assert "isinstance(error, OSError)" not in controller
    assert "range(120)" not in controller
    assert "never came up" not in controller
    assert STARTUP in join
    assert 'agentihooks hive join --wait "$AGENTIHOOKS_HOME/hive.env"' in start
