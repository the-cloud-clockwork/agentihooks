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
    [
        (None, True),
        ("", False),
        ("false", False),
        ("0", False),
        ("no", False),
        ("true", True),
        ("TRUE", True),
        ("1", True),
        (" yes ", True),
    ],
)
def test_the_switch_is_on_unless_the_setting_turns_it_off(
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
    assert pod_identity.name({}) == "pod-0"
    assert pod_identity.name({pod_identity.SETTING: "yes"}) == "pod-0"
    assert pod_identity.own({}) == {"member": "pod-0"}
    assert pod_identity.own({pod_identity.SETTING: "yes"}) == {"member": "pod-0"}


@pytest.mark.feature("hive-pod-identity")
@pytest.mark.parametrize("fault", ["", "unwritten", "never quiet", "always on"])
def test_the_fresh_session_check_fails_once_a_pod_is_not_written_not_judged_or_not_switched(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.hive import presence
    from scripts.swarm import fresh_proof

    if fault == "unwritten":
        monkeypatch.setattr(pod_identity, "named", lambda data: "")
    if fault == "never quiet":
        monkeypatch.setattr(presence, "pod_lost", lambda *args: False)
    if fault == "always on":
        monkeypatch.setattr(pod_identity, "enabled", lambda *args: True)

    assert fresh_proof.CHECKS["hive-pod-identity"]() is not bool(fault)
