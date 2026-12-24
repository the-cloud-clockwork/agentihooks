"""The hub answers a kept admission, and reopens it, only for the pod that asked for it."""

import json
from types import SimpleNamespace

import pytest

from scripts.hive import pod_identity
from scripts.hub import admission
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")


@pytest.mark.feature("hive-pod-owner-acts")
def test_a_kept_admission_is_answered_and_reopened_only_for_the_pod_that_asked(rig: SimpleNamespace) -> None:
    admitted = rig.admitter.admit(SLUG, ask(member="pod-0"))

    assert rig.admitter.admit(SLUG, ask(member="pod-1")) is None
    assert rig.admitter.reopen(SLUG, ask(member="pod-1")) is False
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]
    assert rig.admitter.admit(SLUG, ask(member="pod-0")) == admitted
    assert rig.admitter.reopen(SLUG, ask(member="pod-0")) is True


@pytest.mark.feature("hive-pod-owner-acts")
def test_an_admission_kept_without_a_pod_is_answered_to_any_pod_of_its_hive(rig: SimpleNamespace) -> None:
    admitted = rig.admitter.admit(SLUG, ask())

    assert "member" not in admitted
    assert rig.admitter.admit(SLUG, ask(member="pod-1")) == admitted


@pytest.mark.feature("hive-pod-owner-acts")
def test_the_switch_off_keeps_no_pod_and_answers_the_hive(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "false")
    admitted = rig.admitter.admit(SLUG, ask(member="pod-0"))

    kept = json.loads(rig.store.redis.get(rig.store.key(SLUG, admission.ADMITTED, "t1", "0")))
    assert "member" not in kept
    assert rig.admitter.admit(SLUG, ask(member="pod-1")) == admitted
