import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "deploy" / "helm" / "agentihooks-swarm" / "templates" / "hive-join.yaml"
CHECK = ROOT / "tests" / "chart_hive_join.py"
ENV_NAME = re.compile(r"- name: (AGENTIHOOKS_\w+)")
LITERAL_NAME = re.compile(r'"(AGENTIHOOKS_\w+)"')


@pytest.mark.feature("hive-join-check-covers-every-template-env-name")
def test_the_hive_join_check_expects_every_agentihooks_env_name_the_template_renders() -> None:
    rendered = set(ENV_NAME.findall(TEMPLATE.read_text()))
    expected = set(LITERAL_NAME.findall(CHECK.read_text()))

    assert rendered <= expected
