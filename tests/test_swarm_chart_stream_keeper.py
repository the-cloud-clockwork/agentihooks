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


@pytest.mark.feature("keeper-mends-a-stream-that-keeps-a-history")
def test_the_chart_ships_with_no_history_mended() -> None:
    keeper = yaml.safe_load((CHART / "values.yaml").read_text())["streamKeeper"]
    template = (CHART / "templates" / "stream-keeper.yaml").read_text()

    assert keeper["mendsHistory"] is False
    assert '"mends_history" $keeper.mendsHistory' in template


@pytest.mark.feature("keeper-tells-its-alerts-to-a-topic")
def test_the_chart_ships_the_keeper_with_no_topic_and_hands_the_one_a_release_names_to_its_settings() -> None:
    keeper = yaml.safe_load((CHART / "values.yaml").read_text())["streamKeeper"]
    template = (CHART / "templates" / "stream-keeper.yaml").read_text()

    assert keeper["alertUrl"] == ""
    assert '"alert_url" $keeper.alertUrl' in template
