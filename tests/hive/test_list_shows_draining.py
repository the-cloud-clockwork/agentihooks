"""The hive list names a draining hive as draining, with its reason and since when, on its line and its member lines."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import hive_list_shows_draining
from scripts.hive import cli, fold, pod_identity, registry
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

NOW = 1_793_166_000_000
SINCE = "2026-10-28T05:40:00Z"
HIVE, PART, POD = "06db8fa06259f56a", "1c2fd7a0b34e5968", "worker-hive-pod"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setattr(registry, "wall_ms", lambda: NOW)
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    _hive(redis, HIVE)
    return redis


def _hive(client: Any, hive_id: str) -> None:
    registry.update(client, hive_id, ["ui=no"])
    registry.beat(client, hive_id, {"heartbeat_at": NOW - 1_000})
    registry.join(client, hive_id, POD, NOW - 1_000)


def _drain(client: Any, reason: str, hive_id: str = HIVE) -> None:
    registry.update(client, hive_id, ["draining=yes"], drain=registry.Drain("slave@1-2", reason))


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    capsys.readouterr()
    assert cli.main(["list"]) == 0
    return capsys.readouterr().out.splitlines()


@pytest.mark.feature("hive-list-shows-draining")
def test_a_stored_drain_shows_on_the_hive_line_and_its_member_line_and_changes_nothing_else(
    client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    before = _lines(capsys)
    assert before[0].startswith(f"{HIVE}\tlive\tui=no\t")
    assert before[1] == f"  member {POD}\ttaking agents\theartbeat 1000 ms ago"

    _drain(client, "the build of 02:46")

    assert _lines(capsys) == [
        before[0].replace("\tlive\t", f"\tlive\tdraining since {SINCE}: the build of 02:46\t"),
        f"  member {POD}\tdraining\theartbeat 1000 ms ago",
        *before[2:],
    ]

    registry.update(client, HIVE, ["draining=no"])

    assert _lines(capsys) == before


@pytest.mark.feature("hive-list-shows-draining")
def test_a_new_reason_keeps_the_time_the_hive_began_to_drain(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "true")
    _drain(client, "an earlier drain")
    registry.update(client, HIVE, ["draining=no"])
    _drain(client, "the first reason")
    monkeypatch.setattr(registry, "wall_ms", lambda: NOW + 60_000)
    _drain(client, "the second reason")

    assert f"\tdraining since {SINCE}: the second reason\t" in _lines(capsys)[0]


@pytest.mark.feature("hive-list-shows-draining")
def test_a_reason_with_a_tab_and_a_line_break_stays_in_its_one_column(
    client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _drain(client, "a new\tbuild\nof today")

    assert f"\tdraining since {SINCE}: a new build of today\tui=no\t" in _lines(capsys)[0]


@pytest.mark.feature("hive-list-shows-draining")
def test_a_drain_with_no_history_is_named_without_reason_or_time(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _drain(client, "forgotten")
    records = [{name: value for name, value in hive.items() if name != "drains"} for hive in registry.hives(client)]
    monkeypatch.setattr(registry, "hives", lambda _client: records)

    assert _lines(capsys)[0].startswith(f"{HIVE}\tlive\tdraining\tui=no\t")


@pytest.mark.feature("hive-list-shows-draining")
def test_a_draining_masters_member_is_named_on_its_own_line_alone(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _hive(client, PART)
    monkeypatch.setattr(fold, "owners", lambda *_: {PART: HIVE})
    _drain(client, "the masters move", PART)

    row, member, part, inner = _lines(capsys)

    assert row.startswith(f"{HIVE}\tlive\tui=no\t")
    assert member.startswith(f"  member {POD}\ttaking agents\t")
    assert part == f"  masters member {PART}\t{PART}\tlive\tdraining since {SINCE}: the masters move\trelease=unknown"
    assert inner.startswith(f"  member {POD}\tdraining\t")


@pytest.mark.feature("hive-list-shows-draining")
def test_the_registered_check_passes_on_the_list_and_fails_once_the_setting_is_not_read() -> None:
    assert fresh_proof.CHECKS["hive-list-shows-draining"] is hive_list_shows_draining.listed
    assert hive_list_shows_draining.listed() is True

    hives = registry.hives

    def unread(client: Any) -> list[dict[str, Any]]:
        return [{**hive, "draining": "no"} for hive in hives(client)]

    with patch.object(registry, "hives", unread):
        assert hive_list_shows_draining.listed() is False
