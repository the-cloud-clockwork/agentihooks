"""The hive gauges of two pods stay two series."""

import pytest

from hooks.observability import otel, presence
from scripts.hive import daemon, pod_identity, registry

pytestmark = pytest.mark.unit


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize(("switch", "member"), [("true", {"hive.member": "pod-0"}), ("false", {})])
def test_the_hive_gauges_name_the_pod_only_while_the_switch_is_on(
    monkeypatch: pytest.MonkeyPatch, switch: str, member: dict[str, str]
) -> None:
    calls: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setenv(pod_identity.SETTING, switch)
    monkeypatch.setattr(registry, "member_name", lambda: "pod-0")
    monkeypatch.setattr(registry, "show", lambda client, hive: {"name": "one", "ui": "no"})
    monkeypatch.setattr(daemon.account_sessions, "local_processes", lambda: {"claude": {1: "a"}})
    monkeypatch.setattr(daemon.updater, "installed_version", lambda: "7.7.7")
    monkeypatch.setattr(presence, "export_agents", lambda now: None)
    monkeypatch.setattr("hooks.observability.token_monitor.export_tokens", lambda now: None)
    monkeypatch.setattr(otel, "record_gauge", lambda name, value, attrs: calls.append((name, attrs)))
    client: object = object()

    daemon.emit_presence(client, "hive-9", 12_500)  # pyright: ignore[reportArgumentType]

    attrs = {"hive.id": "hive-9", "hive.name": "one", "hive.headed": "no", "hive.release": "7.7.7", **member}
    assert calls == [(presence.HIVE, attrs), (presence.HIVE_AGENTS, {**attrs, "harness": "claude"})]
