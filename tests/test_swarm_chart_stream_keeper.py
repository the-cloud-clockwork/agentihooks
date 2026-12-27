from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CHART = Path(__file__).resolve().parents[1] / "deploy" / "helm" / "agentihooks-swarm"


@pytest.mark.feature("stream-keeper-looks-until-told-to-act")
def test_the_chart_ships_the_keeper_off_and_looking_only() -> None:
    keeper = yaml.safe_load((CHART / "values.yaml").read_text())["streamKeeper"]
    template = (CHART / "templates" / "stream-keeper.yaml").read_text()

    assert (keeper["enabled"], keeper["acts"]) == (False, False)
    assert '"look_only" (not $keeper.acts)' in template
    assert template.startswith("{{- if and .Values.streamKeeper.enabled (not .Values.hiveOnly) }}")
