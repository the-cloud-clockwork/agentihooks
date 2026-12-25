"""scripts.hive.rollout_halts: the shared rollout leases held past their duration with no healthy release."""

import json
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.feature_checks import rollout_halt
from scripts.hive import registry, rollout, rollout_halts
from scripts.hive.rollout import CHECKING_MARK, micro_time
from scripts.swarm.store import RedisStore
from tests.hive.test_rollout import Cluster, clocked, pod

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
@pytest.mark.parametrize(
    "fault", ["", "by namespace", "exact name only", "bare prefix", "first hive only", "never", "always"]
)
def test_the_registered_check_fails_once_a_halt_is_missed_or_told_to_another_hive(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.swarm import fresh_proof

    def matches(hive: dict[str, Any]) -> bool:
        made = str(hive["made_as"])
        return {
            "by namespace": made == "hives",
            "exact name only": made == "fleet",
            "bare prefix": made.startswith("fleet"),
            "first hive only": made == "fleet" or made.startswith("fleet-"),
            "never": False,
            "always": True,
        }[fault]

    def wrong(store: Any, slug: str, environ: Any) -> list[dict[str, str]]:
        held = [hive for hive in registry.hives(None) if matches(hive)]
        judged = held[:1] if fault == "first hive only" else held
        return rollout_halt.TOLD if any(slug in hive["master_swarms"] for hive in judged) else []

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


JOB_PODS = "/api/v1/namespaces/hive/pods?labelSelector=batch.kubernetes.io%2Fjob-name%3Drollout-release"


class ReleasePods(Cluster):
    """A cluster whose release Job has the pod release-now and the named others, each in its phase."""

    def __init__(self, **others: str) -> None:
        super().__init__()
        self.others = others
        self.refused = False

    def request(self, method: str, path: str, body: Any = None) -> Any:
        if self.refused:
            raise RuntimeError("Kubernetes refused rollout request: 403")
        if path == "/api/v1/namespaces/hive/pods/release-now":
            self.calls.append((method, path, body))
            return {"metadata": {"name": "release-now", "labels": {"batch.kubernetes.io/job-name": "rollout-release"}}}
        if path == JOB_PODS:
            self.calls.append((method, path, body))
            phases = {"release-now": "Running", **self.others}
            return {"items": [{"metadata": {"name": name}, "status": {"phase": phases[name]}} for name in phases]}
        return super().request(method, path, body)


def _release(cluster: Any) -> None:
    rollout.release(cluster, "default", "shared", "hive/own", "hive", "own", start_probe_seconds=120)


def _marked(cluster: Any, mark: str) -> None:
    rollout.acquire(cluster, "default", "shared", "hive/own", timeout=0)
    cluster.lease["metadata"].setdefault("annotations", {})[rollout.RELEASE_FAILED_ANNOTATION] = mark


def _mark(cluster: Cluster) -> str | None:
    mark: str | None = cluster.lease["metadata"].get("annotations", {}).get(rollout.RELEASE_FAILED_ANNOTATION)
    return mark


@pytest.mark.feature("hive-release-heals-its-lost-result")
@pytest.mark.parametrize("ended", ["dies", "loses its rights"])
@pytest.mark.parametrize("phase", ["Failed", "Succeeded"])
def test_a_second_release_frees_the_lease_after_one_that_lost_its_result(
    monkeypatch: pytest.MonkeyPatch, ended: str, phase: str
) -> None:
    cluster: Any = ReleasePods(earlier=phase)
    clock = clocked(monkeypatch, rollout)
    monkeypatch.setenv("POD_NAME", "release-now")
    rollout.acquire(cluster, "default", "shared", "hive/own", timeout=0)

    def lost(*args: Any) -> None:
        if ended == "dies":
            raise SystemExit(137)
        cluster.refused = True
        raise RuntimeError("Kubernetes refused rollout request: 403")

    with monkeypatch.context() as first, pytest.raises((SystemExit, RuntimeError)):
        first.setattr(rollout, "start_probe", lost)
        _release(cluster)
    assert cluster.lease["spec"]["holderIdentity"] == "hive/own"
    assert _mark(cluster) == CHECKING_MARK

    cluster.refused = False
    started = clock.now
    _release(cluster)
    assert clock.now - started == 120
    assert cluster.lease["spec"]["holderIdentity"] == ""
    assert _mark(cluster) is None
    assert cluster.lease["metadata"]["annotations"][rollout.HEALTHY_ANNOTATION] == str(clock.time())


@pytest.mark.feature("hive-release-heals-its-lost-result")
def test_a_healed_release_that_fails_its_start_probe_records_it(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = ReleasePods(earlier="Failed")
    clocked(monkeypatch, rollout)
    monkeypatch.setenv("POD_NAME", "release-now")
    _marked(cluster, CHECKING_MARK)
    cluster.pod_reads = [[pod("worker-a")], [pod("worker-a", restarts=1)]]
    with pytest.raises(rollout.ProbeFailed, match=f"^{rollout.PROBE_FAILED}$"):
        _release(cluster)
    assert cluster.lease["spec"]["holderIdentity"] == "hive/own"
    assert _mark(cluster) == rollout.START_PROBE_FAILED_MARK


@pytest.mark.feature("hive-release-heals-its-lost-result")
def test_a_failed_start_probe_still_refuses_every_later_release(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = ReleasePods(earlier="Failed")
    monkeypatch.setenv("POD_NAME", "release-now")
    _marked(cluster, rollout.START_PROBE_FAILED_MARK)
    calls = len(cluster.calls)
    with pytest.raises(rollout.ProbeFailed, match=f"^{rollout.PROBE_FAILED}$"):
        _release(cluster)
    assert [method for method, _, _ in cluster.calls[calls:]] == ["GET"]
    assert cluster.lease["spec"]["holderIdentity"] == "hive/own"
    assert _mark(cluster) == rollout.START_PROBE_FAILED_MARK


@pytest.mark.feature("hive-release-heals-its-lost-result")
@pytest.mark.parametrize("phase", ["Running", "Pending", "Unknown"])
def test_a_release_beside_a_living_one_refuses_and_writes_nothing(monkeypatch: pytest.MonkeyPatch, phase: str) -> None:
    cluster = ReleasePods(earlier="Failed", living=phase)
    monkeypatch.setenv("POD_NAME", "release-now")
    _marked(cluster, CHECKING_MARK)
    calls = len(cluster.calls)
    with pytest.raises(rollout.ProbeFailed, match=f"^{rollout.OUTCOME_UNRECORDED}$"):
        _release(cluster)
    assert [method for method, _, _ in cluster.calls[calls:]] == ["GET", "GET", "GET"]
    assert cluster.lease["spec"]["holderIdentity"] == "hive/own"
    assert _mark(cluster) == CHECKING_MARK


@pytest.mark.feature("hive-release-heals-its-lost-result")
def test_a_release_whose_own_pod_is_gone_refuses_on_the_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    cluster = ReleasePods()
    original = cluster.request
    monkeypatch.setattr(
        cluster, "request", lambda method, path, body=None: None if "/pods/" in path else original(method, path, body)
    )
    monkeypatch.setenv("POD_NAME", "release-gone")
    _marked(cluster, CHECKING_MARK)
    with pytest.raises(rollout.ProbeFailed, match=f"^{rollout.OUTCOME_UNRECORDED}$"):
        _release(cluster)
    assert _mark(cluster) == CHECKING_MARK
