"""scripts.hive.rollout_halts: the shared rollout leases held past their duration with no healthy release."""

import json
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.feature_checks import rollout_halt
from scripts.hive import registry, rollout_halts
from scripts.hive.rollout import CHECKING_MARK, micro_time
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
    from tests.store_double import StoreDouble

    return RedisStore(StoreDouble())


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


@pytest.mark.feature("hive-rollout-halt-by-name")
def test_a_lease_held_by_a_hive_shown_under_a_code_is_found_by_what_it_was_made_under(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    registry.update(
        store.redis, "06db8fa06259f56a", ["name=hive-jr63", "made-as=swarm-hive-003", f"master-swarms={SLUG}"]
    )
    registry.update(
        store.redis, "0e6c139894bc3d24", ["name=hive-kt42", "made-as=swarm-hive-005", f"master-swarms={OTHER_SLUG}"]
    )
    _kubectl(monkeypatch, _lease_json("hives/swarm-hive-003", renewed=0.0))
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)

    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == [
        {"namespace": "default", "name": "agentihooks-hive-rollout", "holder": "hives/swarm-hive-003"}
    ]
    assert rollout_halts.halted(store, OTHER_SLUG, {rollout_halts.ENV: LEASE}) == []


@pytest.mark.feature("hive-rollout-halt-by-name")
def test_a_hive_named_as_the_holders_namespace_does_not_hold_its_lease(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore
) -> None:
    registry.update(store.redis, "06db8fa06259f56a", ["made-as=hives", f"master-swarms={SLUG}"])
    _kubectl(monkeypatch, _lease_json("hives/swarm-hive-003", renewed=0.0))
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)

    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []


@pytest.mark.feature("hive-rollout-halt-by-name")
@pytest.mark.parametrize(("name", "listed"), [("fleet-blue", True), ("fleet", True), ("fleetblue", False)])
def test_a_lease_is_halted_for_every_hive_its_holder_release_runs(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore, name: str, listed: bool
) -> None:
    registry.update(store.redis, "06db8fa06259f56a", [f"made-as={name}", f"master-swarms={SLUG}"])
    _kubectl(monkeypatch, _lease_json("hives/fleet", renewed=0.0))
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)

    assert bool(rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE})) is listed


@pytest.mark.feature("hive-rollout-halt-by-name")
@pytest.mark.parametrize("fault", ["", "by id", "exact name only", "bare prefix", "first hive only", "never", "always"])
def test_the_registered_check_fails_once_a_halt_is_missed_or_told_to_another_hive(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.swarm import fresh_proof

    row = {"namespace": "probe", "name": "lease", "holder": "hives/fleet"}

    def matches(hive: dict[str, Any]) -> bool:
        made = str(hive["made_as"])
        return {
            "by id": hive["id"] == "fleet",
            "exact name only": made == "fleet",
            "bare prefix": made.startswith("fleet"),
            "first hive only": made == "fleet" or made.startswith("fleet-"),
            "never": False,
            "always": True,
        }[fault]

    def wrong(store: Any, slug: str, environ: Any) -> list[dict[str, str]]:
        held = [hive for hive in registry.hives(None) if matches(hive)]
        judged = held[:1] if fault == "first hive only" else held
        return [row] if any(slug in hive["master_swarms"] for hive in judged) else []

    if fault:
        monkeypatch.setattr(rollout_halts, "halted", wrong)
    assert rollout_halt.listed() is not bool(fault)
    assert fresh_proof.CHECKS["rollout-halt-by-release"] is rollout_halt.listed


def test_a_lease_within_its_duration_is_not_halted(monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    registry.update(store.redis, "swarm-hive-001", [f"master-swarms={SLUG}"])
    _kubectl(monkeypatch, _lease_json("swarm-hive-001/swarm-hive-001", renewed=9_000.0))
    monkeypatch.setattr(rollout_halts.time, "time", lambda: 10_000.0)
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []


def test_a_checking_lease_within_its_duration_is_not_halted(monkeypatch: pytest.MonkeyPatch, store: RedisStore) -> None:
    registry.update(store.redis, "swarm-hive-001", [f"master-swarms={SLUG}"])
    lease = json.loads(_lease_json("swarm-hive-001/swarm-hive-001", renewed=9_000.0))
    lease["metadata"] = {"annotations": {"agentihooks.io/release-failed": CHECKING_MARK}}
    _kubectl(monkeypatch, json.dumps(lease))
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
        "other": (_lease_json("other-ns/swarm-hive-009", renewed=0.0), 0),
        "sub/good-name": (_lease_json("good-ns/goodhive", renewed=0.0), 0),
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
    assert found == [{"namespace": "good-ns", "name": "sub/good-name", "holder": "good-ns/goodhive"}]


def _state_json(holder: str, renewed: float, annotations: dict[str, str] | None = None) -> str:
    lease = json.loads(_lease_json(holder, renewed))
    lease["metadata"] = {"annotations": annotations or {}}
    return json.dumps(lease)


@pytest.mark.feature("hive-rollout-list-state")
def test_lease_lines_read_no_lease_and_call_no_live_command_with_the_env_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _kubectl(monkeypatch, _state_json("", renewed=0.0))
    assert rollout_halts.lease_lines({}, 10_000.0) == []
    assert calls == []


@pytest.mark.feature("hive-rollout-list-state")
@pytest.mark.parametrize(
    ("stdout", "line"),
    [
        (_state_json("", 0.0), "rollout default/agentihooks-hive-rollout\tfree\tholder=none"),
        (
            _state_json("", 0.0, {"agentihooks.io/healthy-at": "9700.5"}),
            "rollout default/agentihooks-hive-rollout\tcooling-off\tholder=none\thealthy 299 s ago\tcool off 1501 s left",
        ),
        (
            _state_json("", 0.0, {"agentihooks.io/healthy-at": "8200.0"}),
            "rollout default/agentihooks-hive-rollout\tfree\tholder=none\thealthy 1800 s ago",
        ),
        (
            _state_json("hive-3/hive-3", 9_000.0),
            "rollout default/agentihooks-hive-rollout\trolling\tholder=hive-3/hive-3",
        ),
        (_state_json("hive-3/hive-3", 0.0), "rollout default/agentihooks-hive-rollout\thalted\tholder=hive-3/hive-3"),
        (
            _state_json("hive-3/hive-3", 9_000.0, {"agentihooks.io/release-failed": "1"}),
            "rollout default/agentihooks-hive-rollout\trelease-failed\tholder=hive-3/hive-3",
        ),
        (
            _state_json("hive-3/hive-3", 9_000.0, {"agentihooks.io/release-failed": CHECKING_MARK}),
            "rollout default/agentihooks-hive-rollout\trolling\tholder=hive-3/hive-3",
        ),
        ("not json", "rollout default/agentihooks-hive-rollout\tunreadable"),
    ],
)
def test_each_lease_reads_as_its_rollout_state(monkeypatch: pytest.MonkeyPatch, stdout: str, line: str) -> None:
    _kubectl(monkeypatch, stdout)
    assert rollout_halts.lease_lines({rollout_halts.ENV: LEASE}, 10_000.0) == [line]


@pytest.mark.feature("hive-rollout-list-state")
@pytest.mark.parametrize(
    "failure",
    [FileNotFoundError("kubectl"), rollout_halts.subprocess.TimeoutExpired("kubectl", rollout_halts.TIMEOUT_S)],
)
def test_a_kubectl_that_cannot_run_reads_as_unreadable(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    def fail(argv: list[str], **kwargs: Any) -> Mock:
        raise failure

    monkeypatch.setattr(rollout_halts.subprocess, "run", fail)
    assert rollout_halts.lease_lines({rollout_halts.ENV: f"bare,{LEASE}, rolls/second "}, 10_000.0) == [
        "rollout default/agentihooks-hive-rollout\tunreadable",
        "rollout rolls/second\tunreadable",
    ]


@pytest.mark.feature("hive-rollout-list-state")
def test_lease_lines_read_each_named_lease_from_its_own_namespace(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _kubectl(monkeypatch, _state_json("", renewed=0.0))
    assert rollout_halts.lease_lines({rollout_halts.ENV: f"{LEASE},rolls/second"}, 10_000.0) == [
        "rollout default/agentihooks-hive-rollout\tfree\tholder=none",
        "rollout rolls/second\tfree\tholder=none",
    ]
    assert calls == [
        ["kubectl", "get", "lease", "agentihooks-hive-rollout", "-n", "default", "-o", "json", "--request-timeout=10s"],
        ["kubectl", "get", "lease", "second", "-n", "rolls", "-o", "json", "--request-timeout=10s"],
    ]


@pytest.mark.feature("hive-rollout-list-state")
@pytest.mark.parametrize(
    ("cool_off", "line"),
    [
        (
            "600",
            "rollout default/agentihooks-hive-rollout\tcooling-off\tholder=none\thealthy 300 s ago\tcool off 300 s left",
        ),
        ("300", "rollout default/agentihooks-hive-rollout\tfree\tholder=none\thealthy 300 s ago"),
        (
            "soon",
            "rollout default/agentihooks-hive-rollout\tcooling-off\tholder=none\thealthy 300 s ago\tcool off 1500 s left",
        ),
        (
            "",
            "rollout default/agentihooks-hive-rollout\tcooling-off\tholder=none\thealthy 300 s ago\tcool off 1500 s left",
        ),
    ],
)
def test_the_cool_off_left_follows_the_configured_cool_off(
    monkeypatch: pytest.MonkeyPatch, cool_off: str, line: str
) -> None:
    _kubectl(monkeypatch, _state_json("", 0.0, {"agentihooks.io/healthy-at": "9700.0"}))
    environ = {rollout_halts.ENV: LEASE, rollout_halts.COOL_OFF_ENV: cool_off}
    assert rollout_halts.lease_lines(environ, 10_000.0) == [line]


@pytest.mark.feature("hive-rollout-list-state")
@pytest.mark.parametrize(
    "failure",
    [FileNotFoundError("kubectl"), rollout_halts.subprocess.TimeoutExpired("kubectl", rollout_halts.TIMEOUT_S)],
)
def test_a_kubectl_that_cannot_run_halts_nothing(
    monkeypatch: pytest.MonkeyPatch, store: RedisStore, failure: Exception
) -> None:
    registry.update(store.redis, "swarm-hive-001", [f"master-swarms={SLUG}"])

    def fail(argv: list[str], **kwargs: Any) -> Mock:
        raise failure

    monkeypatch.setattr(rollout_halts.subprocess, "run", fail)
    assert rollout_halts.halted(store, SLUG, {rollout_halts.ENV: LEASE}) == []
