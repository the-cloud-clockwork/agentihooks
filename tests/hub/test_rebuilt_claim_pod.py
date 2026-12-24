"""The hub rebuilds a lost claim under the pod its agent record names."""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from scripts.hive import execution_events, pod_identity
from tests.hub.test_reconciler import restored as restored
from tests.hub.test_reconciler import rig as rig

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-pod-owner-acts")
@pytest.mark.parametrize(("switch", "pod"), [("true", "pod-0"), ("false", None)])
def test_a_rebuilt_claim_names_the_pod_of_the_agent_record_only_while_the_switch_is_on(
    rig: SimpleNamespace, restored: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, switch: str, pod: str | None
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)

    event = restored.react._restore("rig", replace(rig.agent, member="pod-0"), rig.clock())

    assert ("member" in event.data) is (pod is not None)
    assert event.data.get("member") == pod
    key = execution_events.identity("rig", rig.agent.name, rig.agent.generation)
    stored = json.loads(restored.bus.state(execution_events.STARTS).get(key).value)
    assert stored["data"].get("member") == pod
