"""What a hive writes and sends about its own pod, with the pod identity switch on and off."""

import pytest

from scripts.hive import pod_identity, registry


@pytest.fixture(autouse=True)
def _pod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")
    monkeypatch.setattr(registry, "member_name", lambda: "pod-0")


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize(
    ("value", "on"),
    [(None, False), ("", False), ("false", False), ("0", False), ("true", True), ("TRUE", True), ("1", True)],
)
def test_the_switch_is_off_unless_the_setting_says_yes(
    monkeypatch: pytest.MonkeyPatch, value: str | None, on: bool
) -> None:
    monkeypatch.delenv(pod_identity.SETTING)
    if value is not None:
        monkeypatch.setenv(pod_identity.SETTING, value)

    assert pod_identity.enabled() is on
    assert pod_identity.name() == ("pod-0" if on else "")
    assert pod_identity.own() == ({"member": "pod-0"} if on else {})
    assert pod_identity.named({"member": "pod-1"}) == ("pod-1" if on else "")
    assert pod_identity.named({}) == ""


@pytest.mark.feature("hive-pod-identity")
def test_the_switch_is_read_from_the_environment_a_caller_names() -> None:
    assert pod_identity.name({}) == ""
    assert pod_identity.name({pod_identity.SETTING: "yes"}) == "pod-0"
    assert pod_identity.own({}) == {}
    assert pod_identity.own({pod_identity.SETTING: "yes"}) == {"member": "pod-0"}
