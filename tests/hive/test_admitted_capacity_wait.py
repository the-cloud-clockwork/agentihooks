import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import codex_router, init_agent, select_profile
from scripts.codex_session import serve, supervisor
from scripts.events import factory, memory
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.hive import account_slots, admitted_wait, execution_stop, presence
from scripts.hive.spoke import Spoke, SpokeConfig, claim_key
from scripts.hub import launch_checks, owned_leases, reconciler
from scripts.profiles import binding
from scripts.swarm import launch_check, lease
from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status
from scripts.swarm_v2.runtime.local import LocalHerdrRuntime
from tests.codex_session.test_supervisor import clock as clock
from tests.codex_session.test_supervisor import deps, hub_admitted, launch_spec
from tests.codex_session.test_supervisor import root as root
from tests.codex_session.test_supervisor import server as server
from tests.codex_session.test_supervisor import store as store
from tests.hive.test_spoke import reading
from tests.hub.test_admission import SLUG, ask


@pytest.fixture
def lifecycle(
    hub: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[SimpleNamespace]:
    clock = SimpleNamespace(now=10_000)
    bus: Any = memory.open_bus(BusConfig(), clock=lambda: clock.now)
    config = SpokeConfig(
        hub.store.config(SLUG),
        "eng",
        "hive-a",
        QueuePolicy(max_deliver=2, ack_wait_ms=int(getattr(request, "param", 1_000))),
    )
    event = Envelope(
        "capacity-offer", "task.ready", SLUG, "task", "t1", 0, 1, "readiness", {"lane": "eng", "quota": {}}
    )
    queue = bus.queue(f"swarm.{SLUG}.ready.eng", config.policy)
    queue.offer(event)
    requests: list[SpawnRequest] = []

    def load(given: Envelope) -> SpawnRequest | None:
        admitted = hub.admitter.admit(SLUG, ask(task=given.key, generation=given.version))
        if admitted is None:
            return None
        found = SpawnRequest(config.swarm, "eng", admitted["name"], admitted["task"])
        requests.append(found)
        return found

    def reopen(given: Envelope) -> bool:
        return hub.admitter.reopen(SLUG, ask(task=given.key, generation=given.version))

    tasks: Any = SimpleNamespace(
        request=Mock(side_effect=load), reopen=Mock(side_effect=reopen), failed=Mock(), launched=Mock()
    )
    placed = SimpleNamespace(pane_id="pane-a", harness="codex", account="second", launched_at=1_500)
    runtime = Mock()
    success = Outcome("spawn", Status.OK, "local", placed)
    runtime.spawn.return_value = Outcome(
        "spawn",
        Status.UNAVAILABLE,
        "local",
        {"failure_class": "account_capacity", "harness": "codex"},
        "No account slot available",
    )

    def make() -> Spoke:
        return Spoke(
            config,
            bus,
            runtime,
            tasks,
            reading,
            clock=lambda: clock.now,
            view=lambda: hub.admitter.source.snapshot(SLUG),
        )

    remote = replace(BusConfig(), backend="nats", provision=False)
    monkeypatch.setattr(reconciler, "BusConfig", SimpleNamespace(from_environ=lambda: remote))
    monkeypatch.setattr(owned_leases, "BusConfig", SimpleNamespace(from_environ=lambda: remote))
    monkeypatch.setattr(factory, "open_bus", lambda config: bus.for_swarm(SLUG))
    monkeypatch.setattr(reconciler, "open_bus", lambda config: bus.for_swarm(SLUG))
    monkeypatch.setattr(admitted_wait, "LedgerClient", lambda service: hub.ledger)
    monkeypatch.setattr(presence, "now_ms", lambda: clock.now)
    checks = launch_checks.LaunchChecks(
        bus, hub.store, hub.admitter, clock=lambda: clock.now, stop=lambda *args: execution_stop.UNKNOWN
    )
    try:
        yield SimpleNamespace(
            hub=hub,
            bus=bus,
            config=config,
            event=event,
            queue=queue,
            tasks=tasks,
            runtime=runtime,
            requests=requests,
            success=success,
            clock=clock,
            make=make,
            spoke=make(),
            checks=checks,
        )
    finally:
        bus.close()


@pytest.mark.feature("admitted-account-capacity-wait")
def test_one_admission_survives_refusals_restart_and_delivery_exhaustion(lifecycle: SimpleNamespace) -> None:
    rig = lifecycle
    assert rig.spoke.poll() == "account_wait"
    original = rig.hub.store.agents(SLUG)[0]
    identity = (original.name, original.execution_id, original.generation, original.seat)
    for _ in range(4):
        rig.clock.now += launch_checks.HUNG_MS + 1_001
        rig.spoke = rig.make()
        assert rig.spoke.poll() == "account_wait"
        current = rig.hub.store.agents(SLUG)[0]
        assert (current.name, current.execution_id, current.generation, current.seat) == identity
        assert rig.hub.store.claimant(SLUG, "t1") == original.name
        assert reconciler.legacy_agents(rig.hub.store, SLUG) == []
        assert rig.checks.check(SLUG, rig.clock.now) == []
    rig.runtime.spawn.return_value = rig.success
    rig.clock.now += 1_001
    assert rig.make().poll() == "started"
    assert rig.make().poll() == "empty"
    assert {
        (
            request.name,
            request.task["execution_id"],
            request.task["execution_generation"],
            request.task["claim_generation"],
        )
        for request in rig.requests
    } == {(original.name, original.execution_id, original.generation, 1)}
    rig.tasks.reopen.assert_not_called()
    rig.tasks.failed.assert_not_called()
    events = rig.bus.events.consumer("capacity-proof", f"swarm.{SLUG}.execution.started").fetch(10, 0)
    assert len(events) == 1
    assert (events[0].event.key, events[0].event.version) == (original.execution_id, original.generation)
    assert rig.queue.take(0) is None
    print(
        json.dumps(
            {
                "task": "t1",
                "claim_generation": 1,
                "execution": original.execution_id,
                "execution_generation": original.generation,
                "waits": 5,
                "started": 1,
                "reopened": 0,
            }
        )
    )


@pytest.mark.feature("admitted-account-capacity-wait")
def test_waiting_claim_renewal_keeps_the_same_owner(
    lifecycle: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = lifecycle
    assert rig.spoke.poll() == "account_wait"
    owner = rig.hub.store.agents(SLUG)[0]
    refresh = Mock(wraps=rig.hub.store.refresh)
    monkeypatch.setattr(rig.hub.store, "refresh", refresh)
    legacy = reconciler.legacy_agents(rig.hub.store, SLUG)
    owned_leases.renew(rig.hub.store, SLUG, legacy, 60_000)
    refresh.assert_called_once_with(SLUG, "t1", owner.name, 60_000)
    assert rig.hub.store.claimant(SLUG, "t1") == owner.name


@pytest.mark.feature("admitted-account-capacity-wait")
@pytest.mark.parametrize(
    "changed",
    ["claim", "generation", "cancelled", "hive", "execution"],
    ids=["expired-claim", "task-generation", "cancelled-task", "foreign-hive", "replaced-execution"],
)
def test_stale_wait_ownership_never_launches(
    lifecycle: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    rig = lifecycle
    assert rig.spoke.poll() == "account_wait"
    owner = rig.hub.store.agents(SLUG)[0]
    if changed == "claim":
        rig.hub.store.redis.delete(rig.hub.store.key(SLUG, "claim", "t1"))
    elif changed == "generation":
        rig.hub.rows["t1"]["claim_generation"] += 1
    elif changed == "cancelled":
        rig.hub.rows["t1"]["state"] = "done"
    elif changed == "hive":
        key = rig.hub.admitter._key(SLUG, ask())
        held = json.loads(rig.hub.store.redis.get(key))
        held["hive"] = "hive-b"
        rig.hub.store.redis.set(key, json.dumps(held))
    else:
        monkeypatch.setattr(
            rig.hub.store, "execution_occupants", lambda slug: {owner.seat: replace(owner, generation=2)}
        )
    rig.runtime.spawn.return_value = rig.success
    rig.clock.now += 1_001
    assert rig.make().poll() == "withdrawn"
    assert rig.runtime.spawn.call_count == 1
    rig.tasks.reopen.assert_not_called()


@pytest.mark.feature("admitted-account-capacity-wait")
def test_a_carried_controller_epoch_must_still_match(
    lifecycle: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig = lifecycle
    assert rig.spoke.poll() == "account_wait"
    key = claim_key(rig.event)
    claims = rig.bus.state("spoke-work")
    entry = claims.get(key)
    work = json.loads(entry.value)
    work["controller_epoch"] = 8
    claims.update(key, json.dumps(work).encode(), entry.revision)
    admission_key = rig.hub.admitter._key(SLUG, ask())
    held = json.loads(rig.hub.store.redis.get(admission_key))
    held["task"]["controller_epoch"] = 8
    rig.hub.store.redis.set(admission_key, json.dumps(held))
    monkeypatch.setattr(lease, "current", lambda store, slug: lease.Lease("controller", 9, 999_999))
    rig.runtime.spawn.return_value = rig.success
    rig.clock.now += 1_001
    assert rig.make().poll() == "withdrawn"
    assert rig.runtime.spawn.call_count == 1


@pytest.mark.feature("admitted-account-capacity-wait")
def test_a_resumed_attempt_keeps_a_real_hung_launch_deadline(lifecycle: SimpleNamespace) -> None:
    rig = lifecycle
    assert rig.spoke.poll() == "account_wait"
    rig.clock.now += launch_checks.HUNG_MS * 2
    assert rig.make().poll() == "account_wait"
    assert rig.checks.check(SLUG, rig.clock.now) == []
    rig.runtime.spawn.side_effect = RuntimeError("launch result uncertain")
    rig.clock.now += 1_001
    assert rig.make().poll() == "retry"
    assert rig.checks.check(SLUG, rig.clock.now) == []
    pending = launch_check.pending(rig.hub.store, SLUG)
    entry = next(iter(pending.values()))
    assert entry[launch_checks.PREPARING] == rig.clock.now
    assert entry["account_attempt"] == rig.clock.now
    rig.clock.now += launch_checks.HUNG_MS + 1
    actions = rig.checks.check(SLUG, rig.clock.now)
    assert len(actions) == 1
    assert "reopened t1" in actions[0]
    assert rig.hub.rows["t1"]["state"] == "open"


@pytest.mark.feature("admitted-account-capacity-wait")
def test_publication_failure_after_capacity_recovery_never_respawns(lifecycle: SimpleNamespace) -> None:
    rig = lifecycle
    assert rig.spoke.poll() == "account_wait"
    original = rig.bus.events.publish
    attempts: list[Envelope] = []

    def publish(subject: str, event: Envelope) -> Any:
        attempts.append(event)
        if len(attempts) == 1:
            raise RuntimeError("publication unavailable")
        return original(subject, event)

    rig.bus.events.publish = publish
    rig.runtime.spawn.return_value = rig.success
    rig.clock.now += 1_001
    assert rig.make().poll() == "retry"
    assert rig.make().poll() == "started"
    assert rig.runtime.spawn.call_count == 2
    assert attempts[0] == attempts[1]
    rig.tasks.reopen.assert_not_called()


@pytest.mark.feature("admitted-account-capacity-wait")
def test_local_runtime_tries_other_accounts_without_mutating_capacity() -> None:
    rows = tuple(SimpleNamespace(name=name, harness="codex") for name in ("first", "second", "third"))
    attempts: list[tuple[str, ...]] = []
    placed = SimpleNamespace(pane_id="one-process")

    def spawn(config: Any, lane: str, name: str, task: dict[str, Any]) -> Any:
        excluded = task.get("capacity_excluded", ())
        attempts.append(excluded)
        account = next(row.name for row in rows if row.name not in excluded)
        if account != "third":
            raise admitted_wait.CapacityRefusal("No account slot available", harness="codex", account=account)
        return placed

    herdr: Any = SimpleNamespace(spawn=spawn, _quota_accounts=rows)
    request = SpawnRequest(SimpleNamespace(slug="rig"), "eng", "worker", {"id": "t1"})
    result = LocalHerdrRuntime(herdr).spawn(request)
    assert result.ok and result.value is placed
    assert attempts == [(), ("first",), ("first", "second")]
    assert herdr._quota_accounts is rows
    assert request.task == {"id": "t1"}


@pytest.mark.feature("admitted-account-capacity-wait")
def test_generic_failure_during_an_account_retry_remains_generic() -> None:
    from scripts.swarm.tick import SpawnError

    attempts = Mock(
        side_effect=[
            admitted_wait.CapacityRefusal("slot full", harness="codex", account="first"),
            SpawnError("broken protocol", harness="codex"),
        ]
    )
    herdr: Any = SimpleNamespace(spawn=attempts, _quota_accounts=(SimpleNamespace(name="second", harness="codex"),))
    request = SpawnRequest(SimpleNamespace(slug="rig"), "eng", "worker", {"id": "t1"})
    outcome = LocalHerdrRuntime(herdr).spawn(request)
    assert outcome.status is Status.REFUSED
    assert outcome.detail == "broken protocol"
    assert not admitted_wait.capacity(outcome)
    assert attempts.call_count == 2


@pytest.mark.feature("admitted-account-capacity-wait")
def test_binding_preserves_capacity_and_keeps_ordinary_failure_distinct(tmp_path: Path) -> None:
    report = tmp_path / "binding.json"
    report.write_text(json.dumps({"state": "pending", "harness": "codex"}))
    binding.refuse(report, "No account slot available", failure_class="account_capacity")
    with pytest.raises(binding.Refusal) as capacity:
        binding.wait(report, 1)
    assert capacity.value.failure_class == "account_capacity"
    report.write_text(json.dumps({"state": "pending", "harness": "codex"}))
    binding.refuse(report, "mounted profile canary refused")
    with pytest.raises(binding.Refusal) as ordinary:
        binding.wait(report, 1)
    assert ordinary.value.failure_class == ""
    assert "failure_class" not in json.loads(report.read_text())


@pytest.mark.feature("admitted-account-capacity-wait")
@pytest.mark.parametrize("lifecycle,delay", [(1, 1_000), (30_000, 30_000), (120_000, 60_000)], indirect=["lifecycle"])
def test_wait_backoff_is_bounded_and_does_not_retry_early(lifecycle: SimpleNamespace, delay: int) -> None:
    rig = lifecycle
    assert rig.spoke.poll() == "account_wait"
    work = json.loads(rig.bus.state("spoke-work").get(claim_key(rig.event)).value)
    assert work["retry_at"] == rig.clock.now + delay
    rig.clock.now += delay - 1
    assert rig.make().poll() == "account_wait"
    assert rig.runtime.spawn.call_count == 1
    rig.clock.now += 1
    assert rig.make().poll() == "account_wait"
    assert rig.runtime.spawn.call_count == 2


@pytest.mark.feature("admitted-account-capacity-wait")
@pytest.mark.parametrize("value", [None, "account_capacity", {}, SimpleNamespace(failure_class="account_capacity")])
def test_untyped_unavailable_metadata_never_creates_a_capacity_wait(value: Any) -> None:
    assert not admitted_wait.capacity(Outcome("spawn", Status.UNAVAILABLE, "local", value, "no room"))
    assert not admitted_wait.capacity(
        Outcome("spawn", Status.REFUSED, "local", {"failure_class": "account_capacity"}, "not unavailable")
    )


@pytest.mark.feature("admitted-account-capacity-wait")
def test_capacity_failure_keeps_its_launch_identity() -> None:
    failure = admitted_wait.CapacityRefusal("full", "pane", harness="codex", account="second")
    assert (str(failure), failure.status, failure.pane_id, failure.harness, failure.account) == (
        "full",
        "unavailable",
        "pane",
        "codex",
        "second",
    )
    assert admitted_wait.CapacityRefusal("full").account == ""


@pytest.mark.feature("admitted-account-capacity-wait")
@pytest.mark.parametrize("capacity", [True, False])
def test_serve_reports_only_explicit_routing_capacity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capacity: bool
) -> None:
    error = codex_router.CapacityRefusal("no fresh account seat") if capacity else ValueError("missing profile")
    prepare = Mock(side_effect=error)
    report = Mock()
    monkeypatch.setattr(serve, "prepare", prepare)
    monkeypatch.setattr(codex_router, "_report", report)
    argv = ["serve", "--cwd", str(tmp_path), "--profile", "engineer", "--seat", "eng-1@sw"]
    assert serve.main(argv, {}) == 2
    assert report.call_args.kwargs["status"] == "failed"
    assert report.call_args.kwargs.get("failure_class") == ("account_capacity" if capacity else None)


@pytest.mark.feature("admitted-account-capacity-wait")
@pytest.mark.parametrize("failure_class", ["account_capacity", "spawn", "protocol"])
def test_serve_carries_only_capacity_launch_failure_into_the_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_class: str
) -> None:
    report = tmp_path / "profile.json"
    binding.request(report, "engineer", "codex")
    spec = SimpleNamespace(slug="sw", environ={binding.REPORT: str(report)}, agent=SimpleNamespace(account="second"))
    monkeypatch.setattr(serve, "prepare", lambda *args: spec)
    monkeypatch.setattr(serve, "connect", lambda environ: None)
    monkeypatch.setattr(serve.signal, "signal", Mock())
    closed = Mock()
    monkeypatch.setattr(serve, "close_refused", closed)
    monkeypatch.setattr(
        supervisor, "launch", Mock(side_effect=supervisor.LaunchFailure(failure_class, "No account slot available"))
    )
    args = ["serve", "--cwd", str(tmp_path), "--profile", "engineer", "--seat", "eng-1@sw"]
    assert serve.main(args, {}) == 3
    with pytest.raises(binding.Refusal) as failure:
        binding.wait(report, 1)
    assert failure.value.failure_class == ("account_capacity" if failure_class == "account_capacity" else "")
    closed.assert_not_called()


@pytest.mark.feature("admitted-account-capacity-wait")
@pytest.mark.parametrize("route_status", ["routed", "failed"])
def test_init_agent_prints_the_typed_capacity_binding_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], route_status: str
) -> None:
    home = tmp_path / "engineer" / "codex"
    home.mkdir(parents=True)
    monkeypatch.setattr(
        select_profile,
        "prepare",
        lambda *args: ({"AGENTIHOOKS_PROFILE": "engineer", binding.HOMES["codex"]: str(home)}, args[4]),
    )
    monkeypatch.setattr(init_agent.agent_choice, "choose", lambda *args: ("codex", "explicit"))
    original_request = binding.request
    monkeypatch.setattr(
        binding, "request", lambda report, profile, agent, home: original_request(report, profile, agent)
    )

    def start(launcher: Path, directory: Any, name: str, args: Any, agent: str, environ: Any) -> list[str]:
        init_agent._started_marker(launcher).touch()
        report = f"status={route_status}\naccount=routed-account\n"
        if route_status == "failed":
            report += "failure_class=account_capacity\nerror=No account slot available\n"
        init_agent._route_report(launcher).write_text(report)
        return []

    def refused(report: Path, timeout: float) -> dict[str, Any]:
        raise binding.Refusal("No account slot available", "account_capacity")

    monkeypatch.setattr(init_agent, "_start_herdr", start)
    monkeypatch.setattr(init_agent, "_detach", lambda: False)
    monkeypatch.setattr(binding, "wait", refused)
    args = ["--host", "herdr", "--agent", "codex", "--profile", "engineer", "--dir", str(tmp_path), "--routed-only"]
    assert init_agent.main(args, {"XDG_RUNTIME_DIR": str(tmp_path / "runtime")}) == 3
    output = capsys.readouterr()
    assert "failure_class=account_capacity" in output.out
    if route_status == "routed":
        assert "profile_validation=failed" in output.out
        assert "No account slot available" in output.err
    else:
        assert "routed_only=failed" in output.out


@pytest.mark.feature("admitted-account-capacity-wait")
def test_supervisor_full_slot_leaves_the_admitted_execution_unmodified(
    store: Any, server: Any, clock: Any, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spec = launch_spec(store, server, tmp_path)
    spec = replace(
        spec, agent=replace(spec.agent, account="second"), environ={**spec.environ, account_slots.HIVE_ENV: "m1"}
    )
    admitted = hub_admitted(store, spec)
    before = asdict(admitted)
    reserved = Mock(wraps=supervisor.BindingStore)
    prepared = Mock(wraps=supervisor.execution_home)
    calls: list[tuple[str, str, str]] = []

    def full(
        harness: str, account: str, environ: Mapping[str, str], invoke: Callable[..., Any], *, master: bool = False
    ) -> Any:
        calls.append((harness, account, environ[account_slots.EXECUTION_ENV]))
        raise account_slots.Full("No account slot available")

    monkeypatch.setattr(account_slots, "execute", full)
    monkeypatch.setattr(supervisor, "BindingStore", reserved)
    monkeypatch.setattr(supervisor, "execution_home", prepared)
    with pytest.raises(supervisor.LaunchFailure) as refused:
        supervisor.launch(store, replace(spec, execution_id=admitted.execution_id), deps(server, clock, root))
    assert refused.value.error_class == "account_capacity"
    assert calls == [("codex", "second", admitted.execution_id)]
    assert asdict(store.execution(spec.slug, admitted.execution_id)) == before
    reserved.assert_not_called()
    prepared.assert_not_called()


@pytest.mark.feature("admitted-account-capacity-wait")
def test_supervisor_reservation_wraps_adoption_and_releases_the_routed_account_once(
    store: Any, server: Any, clock: Any, root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.swarm.test_dispatch_seat import hive_member

    spec = launch_spec(store, server, tmp_path)
    spec = replace(
        spec, agent=replace(spec.agent, account="second"), environ={**spec.environ, account_slots.HIVE_ENV: "m1"}
    )
    admitted = hub_admitted(store, spec)
    hive_member(monkeypatch)
    takes: list[tuple[str, str, str]] = []
    returned: list[tuple[str, str, str, str]] = []

    def execute(
        harness: str, account: str, environ: Mapping[str, str], invoke: Callable[..., Any], *, master: bool = False
    ) -> Any:
        child = {
            key: value
            for key, value in environ.items()
            if key not in (account_slots.HIVE_ENV, account_slots.EXECUTION_ENV)
        }
        if account_slots.HIVE_ENV in environ:
            takes.append((harness, account, environ[account_slots.EXECUTION_ENV]))
        return invoke(child)

    monkeypatch.setattr(account_slots, "execute", execute)
    monkeypatch.setattr(
        account_slots,
        "release",
        lambda hive, execution, harness, account: returned.append((hive, execution, harness, account)),
    )
    started = supervisor.launch(store, replace(spec, execution_id=admitted.execution_id), deps(server, clock, root))
    assert takes == [("codex", "second", admitted.execution_id)]
    assert started.agent.account == "second"
    assert started.slot_hive == "m1"
    supervisor.finish(store, spec.slug, started, 2_000)
    assert returned == [("m1", admitted.execution_id, "codex", "second")]


def test_development_bus_recovery_keeps_one_admission_and_one_started_event(
    lifecycle: SimpleNamespace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events import nats
    from scripts.hive import buckets
    from tests.events import nats_server

    rig = lifecycle
    with nats_server.running(tmp_path / "isolated-bus") as url:
        config = BusConfig(backend="nats", url=url)
        admin: Any = nats.open_bus(config)
        buckets.provision(admin)
        member_config = replace(config, provision=False)
        member = nats.open_bus(member_config)
        monkeypatch.setattr(factory, "open_bus", lambda config: nats.open_bus(member_config))
        monkeypatch.setattr(reconciler, "open_bus", lambda config: nats.open_bus(member_config))
        queue = admin.queue(f"swarm.{SLUG}.ready.eng", rig.config.policy)
        queue.offer(rig.event)

        def spoke(bus: Any) -> Spoke:
            return Spoke(
                rig.config,
                bus,
                rig.runtime,
                rig.tasks,
                reading,
                clock=lambda: rig.clock.now,
                view=lambda: rig.hub.admitter.source.snapshot(SLUG),
            )

        try:
            assert spoke(member).poll(500) == "account_wait"
            original = rig.hub.store.agents(SLUG)[0]
            member.close()
            member = nats.open_bus(member_config)
            rig.clock.now += 1_001
            assert spoke(member).poll(500) == "account_wait"
            rig.runtime.spawn.return_value = rig.success
            rig.clock.now += 1_001
            assert spoke(member).poll(500) == "started"
            events = admin.events.consumer("development-proof", f"swarm.{SLUG}.execution.started").fetch(10, 500)
            assert len(events) == 1
            assert events[0].event.key == original.execution_id
            assert events[0].event.version == original.generation
            assert rig.hub.store.claimant(SLUG, "t1") == original.name
            assert len(rig.hub.store.executions(SLUG, original.seat)) == 1
            rig.tasks.reopen.assert_not_called()
            print(
                json.dumps(
                    {
                        "backend": "nats",
                        "claim": original.name,
                        "execution": original.execution_id,
                        "generation": original.generation,
                        "started": len(events),
                        "reopened": 0,
                    }
                )
            )
        finally:
            member.close()
            admin.close()
