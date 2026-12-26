"""agentihooks hive list: the shared hive rollout leases' state after the hives, only when a lease is configured."""

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest

from scripts.hive import cli, registry, rollout_halts

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

HIVE_LINE = (
    "old\tstale\tui=no\tworkers=0 of unknown (auto)\tagents=0\texcluded=master\theadroom=missing\trelease=unknown\n"
)


@pytest.fixture
def redis() -> "StoreClient":
    from tests.store_double import StoreDouble

    return StoreDouble()


def _listed(redis: "StoreClient", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> str:
    monkeypatch.setattr(cli, "redis_client", lambda: redis)
    monkeypatch.setattr(cli, "now_ms", lambda: 10_000_000)
    registry.update(redis, "old", ["ui=no"])
    assert cli.main(["list"]) == 0
    return capsys.readouterr().out


def _no_kubectl(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []

    def missing(argv: list[str], **kwargs: Any) -> Mock:
        calls.append(argv)
        raise FileNotFoundError("kubectl")

    monkeypatch.setattr(rollout_halts.subprocess, "run", missing)
    return calls


@pytest.mark.feature("hive-rollout-list-state")
def test_hive_list_output_is_unchanged_with_no_rollout_lease_configured(
    redis: "StoreClient", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(rollout_halts.ENV, raising=False)
    calls = _no_kubectl(monkeypatch)
    assert _listed(redis, monkeypatch, capsys) == HIVE_LINE
    assert calls == []


@pytest.mark.feature("hive-rollout-list-state")
def test_hive_list_prints_each_configured_rollout_lease_after_the_hives(
    redis: "StoreClient", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lease = {
        "spec": {"holderIdentity": ""},
        "metadata": {"annotations": {"agentihooks.io/healthy-at": "9700.0"}},
    }
    monkeypatch.setattr(
        rollout_halts.subprocess, "run", lambda argv, **kwargs: Mock(returncode=0, stdout=json.dumps(lease))
    )
    monkeypatch.setenv(rollout_halts.ENV, "default/agentihooks-hive-rollout")
    assert _listed(redis, monkeypatch, capsys) == (
        HIVE_LINE + "rollout default/agentihooks-hive-rollout\tcooling-off\tholder=none\thealthy 300 s ago"
        "\tcool off 1500 s left\n"
    )


@pytest.mark.feature("hive-rollout-list-state")
def test_hive_list_still_prints_every_hive_when_kubectl_cannot_run(
    redis: "StoreClient", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _no_kubectl(monkeypatch)
    monkeypatch.setenv(rollout_halts.ENV, "default/agentihooks-hive-rollout")
    assert _listed(redis, monkeypatch, capsys) == HIVE_LINE + "rollout default/agentihooks-hive-rollout\tunreadable\n"
