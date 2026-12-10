"""scripts.hive.rollout_halts: the shared rollout leases held past their duration with no healthy release."""

import json
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import registry, rollout_halts
from scripts.hive.rollout import micro_time
from scripts.swarm.store import RedisStore

SLUG = "rig-grade-swarm"
OTHER_SLUG = "other-swarm"
LEASE = "default/agentihooks-hive-rollout"


def _lease_json(holder: str, renewed: float, duration: int = 3600) -> str:
    return json.dumps(
        {"spec": {"holderIdentity": holder, "leaseDurationSeconds": duration, "renewTime": micro_time(renewed)}}
    )


def _kubectl(monkeypatch: pytest.MonkeyPatch, stdout: str, returncode: int = 0) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Mock:
        calls.append(argv)
        return Mock(returncode=returncode, stdout=stdout)

    monkeypatch.setattr(rollout_halts.subprocess, "run", fake_run)
    return calls


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    return RedisStore(fakeredis.FakeRedis(decode_responses=True))


def test_an_unset_env_reads_no_lease_and_calls_no_live_command(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    calls = _kubectl(monkeypatch, _lease_json("swarm-hive-001/swarm-hive-001", renewed=0.0))
    assert rollout_halts.halted(store, SLUG, {}) == []
    assert calls == []


def test_a_held_expired_lease_whose_hive_serves_the_swarm_is_halted(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    registry.update(store.redis, "swarm-hive-001", [f"master-swarms={SLUG}"])
    calls = _kubectl(monkeypatch, _lease_json("swarm-hive-001/swarm-hive-001", renewed=0.0))
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == [
        {"namespace": "default", "name": "agentihooks-hive-rollout", "holder": "swarm-hive-001/swarm-hive-001"}
    ]
    assert calls == [
        ["kubectl", "get", "lease", "agentihooks-hive-rollout", "-n", "default", "-o", "json", "--request-timeout=10s"]
    ]


def test_a_lease_within_its_duration_is_not_halted(monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    registry.update(store.redis, "swarm-hive-001", [f"master-swarms={SLUG}"])
    _kubectl(monkeypatch, _lease_json("swarm-hive-001/swarm-hive-001", renewed=9_000.0))
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []


def test_a_halt_for_a_hive_serving_another_swarm_is_not_reported(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    registry.update(store.redis, "swarm-hive-001", [f"master-swarms={OTHER_SLUG}"])
    _kubectl(monkeypatch, _lease_json("swarm-hive-001/swarm-hive-001", renewed=0.0))
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []


def test_a_free_lease_is_not_halted(monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    _kubectl(monkeypatch, json.dumps({"spec": {"holderIdentity": ""}}))
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []


def test_an_unreadable_lease_is_skipped(monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    _kubectl(monkeypatch, "", returncode=1)
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []


def test_the_env_checks_every_configured_lease(monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    registry.update(store.redis, "swarm-hive-003", [f"master-swarms={SLUG}"])
    calls = _kubectl(monkeypatch, _lease_json("swarm-hive-003/swarm-hive-003", renewed=0.0))
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)
    environ = {rollout_halts.ENV: f"team/rollout-a,{LEASE}"}
    found = rollout_halts.halted(store, SLUG, environ)
    assert [call[3] for call in calls] == ["rollout-a", "agentihooks-hive-rollout"]
    assert found == [
        {"namespace": "team", "name": "rollout-a", "holder": "swarm-hive-003/swarm-hive-003"},
        {"namespace": "default", "name": "agentihooks-hive-rollout", "holder": "swarm-hive-003/swarm-hive-003"},
    ]


def test_the_kubectl_read_passes_the_exact_subprocess_kwargs(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> Mock:
        captured.update(kwargs)
        return Mock(returncode=0, stdout=_lease_json("hive/hive", renewed=0.0))

    monkeypatch.setattr(rollout_halts.subprocess, "run", fake_run)
    rollout_halts._lease("default", "agentihooks-hive-rollout")
    assert captured == {
        "capture_output": True,
        "text": True,
        "timeout": rollout_halts.TIMEOUT_S,
        "check": False,
    }


def test_a_nonzero_exit_is_unreadable_even_with_valid_json_on_stdout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        rollout_halts.subprocess,
        "run",
        lambda argv, **kwargs: Mock(returncode=1, stdout=_lease_json("hive/hive", renewed=0.0)),
    )
    assert rollout_halts._lease("default", "agentihooks-hive-rollout") is None


def test_a_lease_with_no_spec_key_is_skipped_without_crashing(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    _kubectl(monkeypatch, json.dumps({"status": "ok"}))
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []


def test_an_absent_holder_identity_never_falls_back_to_a_placeholder_hive(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    registry.update(store.redis, "XXXX", [f"master-swarms={SLUG}"])
    lease = json.dumps({"spec": {"leaseDurationSeconds": 3600, "renewTime": micro_time(0.0)}})
    _kubectl(monkeypatch, lease)
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []


def test_a_full_scan_skips_every_malformed_or_mismatched_pair_without_stopping_the_scan(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    registry.update(store.redis, "swarm-hive-009", [f"master-swarms={OTHER_SLUG}"])
    registry.update(store.redis, "goodhive", [f"master-swarms={SLUG}"])
    responses = {
        "unreadable": ("", 1),
        "free": (_lease_json("", renewed=0.0), 0),
        "other": (_lease_json("swarm-hive-009/x", renewed=0.0), 0),
        "sub/good-name": (_lease_json("goodhive/sub/replica", renewed=0.0), 0),
    }
    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: Any) -> Mock:
        calls.append(argv)
        stdout, returncode = responses.get(argv[3], ("", 1))
        return Mock(returncode=returncode, stdout=stdout)

    monkeypatch.setattr(rollout_halts.subprocess, "run", fake_run)
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)
    environ = {rollout_halts.ENV: "x/,ns/unreadable,ns/free,other-ns/other,good-ns/sub/good-name"}
    found = rollout_halts.halted(store, SLUG, environ)
    assert found == [{"namespace": "good-ns", "name": "sub/good-name", "holder": "goodhive/sub/replica"}]
