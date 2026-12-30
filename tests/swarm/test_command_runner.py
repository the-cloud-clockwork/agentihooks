import subprocess
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import cli, command_runner, commands
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.inbox.test_wake import FakeHerdr
from tests.swarm.test_quota_refresh import SIX, answered, decide, fake_quota, prober_round, six_accounts
from tests.swarm.test_tick import FakeLedger, FakeRuntime

pytestmark = pytest.mark.usefixtures("tick_github")


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    saved = RedisStore(StoreDouble())
    saved.create(SwarmConfig("sw", ".", 0, 0, state="paused", repo_origin="https://github.com/o/r.git"))
    return saved


@pytest.mark.feature("tick-tests-no-live-github")
@pytest.mark.parametrize("live_state", ["red-promotion", "timeout"])
def test_tick_executes_queued_control_then_publishes_its_result(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, tick_github: Mock, live_state: str
) -> None:
    from scripts.swarm import promotion_watch

    monkeypatch.setenv("SWARM_HIVE_ID", "home")
    live = Mock(
        return_value=subprocess.CompletedProcess(
            ["gh"], 0, '{"id": 42, "conclusion": "failure", "head_sha": "dev"}', ""
        ),
        side_effect=subprocess.TimeoutExpired("gh", 60) if live_state == "timeout" else None,
    )
    monkeypatch.setattr(promotion_watch.refresh, "__defaults__", (live,))
    calls = []

    def run(argv: list[str], env: dict[str, str]) -> str:
        calls.append((argv, env))
        store.update("sw", max_eng=2)
        return ""

    monkeypatch.setattr(command_runner, "run", run)
    commands.submit(store, "sw", "swarm", ["set", "max-eng-agents=2"])
    result = cli.run_tick(store, "sw", FakeLedger([]), FakeRuntime(), FakeHerdr({}))
    assert "control swarm acknowledged" in result
    assert calls[0][0] == ["swarm", "sw", "set", "max-eng-agents=2"]
    assert calls[0][1]["AGENTIHOOKS_AGENT_NAME"] == "operator"
    assert calls[0][1]["AGENTIHOOKS_CONTROL_SOURCE"] == "page"
    assert commands.view(store, "sw")["config"]["max_eng"] == 2
    assert commands.rows(store, "sw")[0]["state"] == "acknowledged"
    cli.run_tick(store, "sw", FakeLedger([]), FakeRuntime(), FakeHerdr({}))
    assert len(calls) == 1
    assert any(call.args[0] == "swarm.dev_red" and call.args[2] is live for call in tick_github.rest.call_args_list)
    live.assert_not_called()


@pytest.mark.feature("tick-tests-no-live-github")
def test_tick_actions_wait_uses_fake_cached_run_read(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, tick_github: Mock
) -> None:
    from scripts.swarm import idle, run_wait, waits

    monkeypatch.setenv("SWARM_HIVE_ID", "home")
    now = cli.now_ms()
    agent = AgentRecord("engineer@a1b2c3-0009", "eng", "t1", started_at=now)
    store.put_agent("sw", agent)
    runtime = FakeRuntime()
    runtime.live.add(agent.name)
    target = "https://github.com/acme/repo/actions/runs/42"
    idle.declare_wait(store.redis, "sw", agent.name, now + 600000, "checks", now, on=waits.on("checks", target))
    download = Mock(return_value=b'{"status":"in_progress","conclusion":null}')
    login = Mock(return_value=Mock(download=download))
    monkeypatch.setattr(run_wait.stack, "login_source_control", login)
    ledger = FakeLedger([{"id": "t1", "state": "claimed", "claimed_by": agent.name}])

    cli.run_tick(store, "sw", ledger, runtime, FakeHerdr({}))

    assert any(call.args[0] == "repos/acme/repo/actions/runs/42" for call in tick_github.run.call_args_list)
    login.assert_not_called()
    download.assert_not_called()
    held = idle.wait(store.redis, "sw", agent.name)
    assert held is not None
    assert held["on"] == waits.on("checks", target)


@pytest.mark.feature("tick-tests-run-read")
def test_tick_fake_blocks_cached_run_fetch(tick_github: Mock) -> None:
    from scripts.swarm import github_reads

    fetch = Mock(return_value={"status": "in_progress"})
    endpoint = "repos/acme/repo/actions/runs/42"
    with pytest.raises(FileNotFoundError, match="GitHub is offline in tick tests"):
        github_reads.run(endpoint, 1, fetch)

    tick_github.run.assert_called_once_with(endpoint, 1, fetch)
    fetch.assert_not_called()


def test_other_hive_cannot_tick_or_accept_commands(store, monkeypatch):
    commands.bind(store, "sw", "home")
    monkeypatch.setenv("SWARM_HIVE_ID", "other")
    commands.submit(store, "sw", "swarm", ["pause"])
    assert cli.run_tick(store, "sw") == ["the swarm belongs to another hive"]
    assert commands.rows(store, "sw")[0]["state"] == "pending"


def test_termination_still_requires_membership_and_successful_dry_run(store, monkeypatch):
    run = Mock(return_value="")
    monkeypatch.setattr(command_runner, "run", run)
    row = {"command": "swarm", "argv": ["terminate", "a"]}
    assert command_runner.execute(store, "sw", row) == "agent is not in this swarm"
    run.assert_not_called()
    store.put_agent("sw", AgentRecord("a", "eng", "t"))
    assert command_runner.execute(store, "sw", row) == ""
    assert [call.args[0] for call in run.call_args_list] == [
        ["terminate-agent", "a", "--type", "any", "--now", "--dry-run"],
        ["terminate-agent", "a", "--type", "any", "--now"],
    ]
    run.reset_mock()
    run.return_value = "dry run refused"
    assert command_runner.execute(store, "sw", row) == "dry run refused"
    assert run.call_count == 1


def test_doctor_and_unknown_command_results(store, monkeypatch):
    run = Mock(return_value="doctor failed")
    monkeypatch.setattr(command_runner, "run", run)
    assert command_runner.execute(store, "sw", {"command": "doctor", "argv": ["stop"]}) == "doctor failed"
    assert run.call_args.args[0] == ["doctor", "sw", "stop"]
    run.reset_mock()
    assert command_runner.execute(store, "sw", {"command": "wrong", "argv": []}) == "unknown control command"
    run.assert_not_called()


def test_quota_refresh_is_executed_on_the_hive(store, monkeypatch):
    from scripts import agents_quota

    monkeypatch.setattr(agents_quota, "refresh_page_quota", lambda probe: probe())
    run = Mock(return_value="quota failed")
    monkeypatch.setattr(command_runner, "run", run)
    assert command_runner.execute(store, "sw", {"command": "quota", "argv": []}) == "quota failed"
    assert run.call_args.args[0] == ["quota", "--refresh", "--json"]


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
def test_the_tick_stores_the_answer_of_the_quota_request_it_takes(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The pass answers from its last decision: a probe or an account read would outlast its step budget."""
    from scripts.swarm import quota_refresh

    reader = fake_quota(monkeypatch)
    decide(store, six_accounts(100.0, 60.0))
    commands.publish(store, "sw", {"agents": [], "tasks": {}, "quota": {"probed_at": 100.0, "rows": []}}, {})
    quota_refresh.request(store, "sw")
    assert command_runner.consume(store, "sw") == ["control quota acknowledged"]
    assert answered(store) == [(name.replace("-", "_"), 60.0) for _, name in SIX]
    shown = commands.view(store, "sw")["quota"]
    assert (shown["probed_at"], len(shown["rows"])) == (100.0, 6)
    probe: Any = command_runner.run
    probe.assert_not_called()
    reader.assert_not_called()


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
def test_an_answer_of_the_tick_never_replaces_a_newer_one(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import quota_refresh

    fake_quota(monkeypatch)
    decide(store, six_accounts(100.0, 60.0))
    quota_refresh.request(store, "sw")
    prober_round(store)
    quota_refresh.request(store, "sw")
    assert command_runner.consume(store, "sw") == ["control quota acknowledged"]
    assert answered(store) == [(name.replace("-", "_"), 40.0) for _, name in SIX]
    decide(store, six_accounts(300.0, 20.0))
    quota_refresh.request(store, "sw")
    command_runner.consume(store, "sw")
    assert answered(store) == [(name.replace("-", "_"), 20.0) for _, name in SIX]


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
def test_a_failed_quota_refresh_stores_no_answer(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import quota_refresh

    reader = fake_quota(monkeypatch, "quota failed")
    decide(store, six_accounts(100.0, 60.0))
    quota_refresh.request(store, "sw")
    assert prober_round(store) == ["sw: control quota failed"]
    client: Any = store.redis
    assert client.get(quota_refresh.page_key(store, "sw")) is None
    reader.assert_not_called()


@pytest.mark.feature("quota-refresh-answer-stored-by-its-runner")
def test_an_answer_that_cannot_be_built_fails_its_row_and_the_next_command_still_runs(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import capacity, quota_refresh

    fake_quota(monkeypatch)
    monkeypatch.setattr(capacity, "read", Mock(side_effect=ValueError("unreadable reading")))
    quota_refresh.request(store, "sw")
    commands.submit(store, "sw", "swarm", ["pause"])
    assert command_runner.consume(store, "sw") == ["control quota failed", "control swarm acknowledged"]
    assert commands.rows(store, "sw")[0]["error"] == "the quota answer was not stored: unreadable reading"


def test_tool_failure_is_acknowledged_without_retrying(store, monkeypatch):
    monkeypatch.setenv("SWARM_HIVE_ID", "home")
    monkeypatch.setattr(command_runner.shutil, "which", lambda name: "/missing/agentihooks")
    failed = Mock(side_effect=subprocess.TimeoutExpired(["agentihooks"], 60))
    monkeypatch.setattr(command_runner.subprocess, "run", failed)
    commands.submit(store, "sw", "swarm", ["pause"])
    assert command_runner.consume(store, "sw") == ["control swarm failed"]
    assert commands.rows(store, "sw")[0]["error"] == "Command '['agentihooks']' timed out after 60 seconds"
    assert command_runner.consume(store, "sw") == []
    assert failed.call_count == 1


def test_invalid_plan_metadata_does_not_fail_a_completed_tick(store):
    ledger = FakeLedger([{"id": "t", "depends_on": ["missing"]}])
    cli.run_tick(store, "sw", ledger, FakeRuntime(), FakeHerdr({}))
    view = commands.view(store, "sw")
    assert view["plan_shape"] == {"error": "plan has unknown dependencies: missing"}
    assert view["tasks"]["open"] == 1


def test_worker_tool_deadlines_remain_specific_to_quota(monkeypatch):
    monkeypatch.setattr(command_runner.shutil, "which", lambda name: "/tools/agentihooks")
    calls = []

    def tool(argv, **kwargs):
        calls.append((argv, kwargs["timeout"]))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(command_runner.subprocess, "run", tool)
    assert command_runner.run(["swarm", "sw", "pause"], {}) == ""
    assert command_runner.run(["quota", "--refresh", "--json"], {}) == ""
    assert calls == [
        (["/tools/agentihooks", "swarm", "sw", "pause"], 60),
        (["/tools/agentihooks", "quota", "--refresh", "--json"], 120),
    ]


def test_quota_and_termination_run_with_operator_identity(store, monkeypatch):
    from scripts import agents_quota

    monkeypatch.setattr(agents_quota, "refresh_page_quota", lambda probe: probe())
    store.put_agent("sw", AgentRecord("a", "eng", "t"))
    seen = []

    def run(argv, env):
        identity, source = env.get("AGENTIHOOKS_AGENT_NAME"), env.get("AGENTIHOOKS_CONTROL_SOURCE")
        assert identity == "operator"
        assert source == "page"
        seen.append(argv)
        return ""

    monkeypatch.setattr(command_runner, "run", run)
    assert command_runner.execute(store, "sw", {"command": "quota", "argv": []}) == ""
    commands.submit(store, "sw", "swarm", ["terminate", "a"])
    assert command_runner.consume(store, "sw") == ["control swarm acknowledged"]
    assert seen == [
        ["quota", "--refresh", "--json"],
        ["terminate-agent", "a", "--type", "any", "--now", "--dry-run"],
        ["terminate-agent", "a", "--type", "any", "--now"],
    ]


def test_hive_can_publish_an_empty_ledger(store):
    command_runner.publish(store, "sw", {})
    assert commands.workspaces(store, "sw") == {}
    assert commands.view(store, "sw")["tasks"] == {"open": 0, "claimed": 0, "blocked": 0, "pr": 0, "done": 0}


def test_commands_carry_epoch_and_refuse_stale_submission(store):
    from scripts.swarm import lease
    from scripts.swarm.store import SwarmError

    held = lease.acquire(store, "sw", commands.hive_id())
    sent = commands.submit(store, "sw", "swarm", ["pause"])
    assert sent["epoch"] == held.epoch
    assert lease.release(store, "sw", held)
    lease.acquire(store, "sw", commands.hive_id())
    with pytest.raises(SwarmError) as error:
        commands.submit(store, "sw", "swarm", ["pause"], epoch=held.epoch)
    assert str(error.value) == "the controller lease is stale"
    calls = []
    assert commands.consume(store, "sw", commands.hive_id(), lambda row: calls.append(row) or "") == [
        "control swarm failed"
    ]
    assert calls == []
    assert commands.rows(store, "sw")[0]["error"] == "the controller lease is stale"


@pytest.mark.parametrize("mode", ["compose", "distributed"])
def test_controller_nonlocal_runs_tick_without_spawning(store, monkeypatch, mode):
    from scripts.swarm import controller, lease

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", mode)
    runtime = FakeRuntime()
    ledger = FakeLedger([{"id": "task", "title": "Work", "state": "open", "phase": ""}])
    store.update("sw", state="running", max_eng=1)
    result = controller.run_once(store, ledger=ledger, runtime=runtime, messenger=FakeHerdr({}))
    assert list(result) == ["sw"]
    assert lease.current(store, "sw").owner == commands.hive_id()
    assert runtime.spawned == []
    assert runtime.masters == []
    assert ledger.state("sw")["tasks"][0]["state"] == "open"


def test_controller_fences_ledger_and_spawn_writes(store):
    from scripts.swarm import controller, lease
    from scripts.swarm.store import SwarmError

    runtime = FakeRuntime()
    ledger = FakeLedger([])
    held = lease.acquire(store, "sw", "home")
    guarded_runtime = controller.FencedRuntime(store, "sw", held, runtime, "local")
    with lease.held_pass(store, "sw", held):
        assert lease.epoch_for("sw") == 1
        guarded_runtime.spawn(store.config("sw"), "eng", "one", {"id": "t"})
    assert runtime.tasks[0]["controller_epoch"] == 1
    assert lease.epoch_for("sw") is None
    assert lease.release(store, "sw", held)
    lease.acquire(store, "sw", "other")
    with pytest.raises(SwarmError) as error, lease.held_pass(store, "sw", held):
        ledger.update_task("sw", "t", {"state": "claimed"})
    assert str(error.value) == "the controller lease is stale"
    assert len(runtime.spawned) == 1


def test_spawn_receiver_refuses_epoch_after_launch_preparation(store, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from scripts.swarm import lease, runtime
    from scripts.swarm.store import SwarmError

    held = lease.acquire(store, "sw", "home")
    calls = []
    monkeypatch.setattr(runtime, "connect", lambda: store, raising=False)
    receiver = runtime.HerdrRuntime(home=tmp_path, run=lambda *args, **kwargs: calls.append(args))
    assert lease.release(store, "sw", held)
    lease.acquire(store, "sw", "other")
    with pytest.raises(SwarmError) as error:
        receiver._launch(
            SimpleNamespace(slug="sw"), "eng", "t", "one", ["--dir", "/repo", "--agent", "claude"], controller_epoch=1
        )
    assert str(error.value) == "the controller lease is stale"
    assert calls == []


def test_new_epoch_waits_while_the_old_tick_is_still_locked(store, monkeypatch):
    from scripts.swarm import lease

    monkeypatch.setenv("SWARM_HIVE_ID", "home")
    held = lease.acquire(store, "sw", "home")
    store.redis.set(store.key("sw", "tick-lock"), '{"epoch": 1, "token": "old tick"}', px=600000)
    assert cli.run_tick(store, "sw", FakeLedger([]), FakeRuntime(), FakeHerdr({})) == ["another tick is running"]
    assert lease.release(store, "sw", held)
    monkeypatch.setenv("SWARM_HIVE_ID", "other")
    assert cli.run_tick(store, "sw", FakeLedger([]), FakeRuntime(), FakeHerdr({})) == ["another tick is running"]
    assert lease.current(store, "sw").epoch == 2
    assert lease.current(store, "sw").owner == "other"
    assert store.redis.get(store.key("sw", "tick-lock")) == '{"epoch": 1, "token": "old tick"}'
    store.redis.delete(store.key("sw", "tick-lock"))
    result = cli.run_tick(store, "sw", FakeLedger([]), FakeRuntime(), FakeHerdr({}))
    assert "another tick is running" not in result
    assert store.redis.get(store.key("sw", "tick-lock")) is None


def test_old_tick_cannot_release_a_new_epochs_lock(store):
    import json

    from scripts.swarm import controller, lease

    first = lease.acquire(store, "sw", "home")
    old = controller.take_tick_lock(store, "sw", first, 10000)
    assert json.loads(old)["epoch"] == 1
    assert store.redis.pttl(store.key("sw", "tick-lock")) > 9000
    assert lease.release(store, "sw", first)
    second = lease.acquire(store, "sw", "other")
    assert controller.take_tick_lock(store, "sw", second, 10000) is None
    store.redis.delete(store.key("sw", "tick-lock"))
    new = controller.take_tick_lock(store, "sw", second, 10000)
    assert json.loads(new)["epoch"] == 2
    assert old != new
    controller.release_tick_lock(store, "sw", old)
    assert store.redis.get(store.key("sw", "tick-lock")) == new
    controller.release_tick_lock(store, "sw", new)
    assert store.redis.get(store.key("sw", "tick-lock")) is None


def test_tick_lock_conflicts_fail_closed(store, monkeypatch):
    from scripts.storage.errors import Changed
    from scripts.swarm import controller, lease

    held = lease.acquire(store, "sw", "home")
    token = controller.take_tick_lock(store, "sw", held, 10000)
    pipeline = store.redis.pipeline

    def conflicting_pipeline():
        pipe = pipeline()
        pipe.execute = lambda: (_ for _ in ()).throw(Changed("conflict"))
        return pipe

    monkeypatch.setattr(store.redis, "pipeline", conflicting_pipeline)
    controller.release_tick_lock(store, "sw", token)
    assert store.redis.get(store.key("sw", "tick-lock")) == token
    assert lease.release(store, "sw", held) is False
    store.redis.delete(store.key("sw", "tick-lock"))
    assert controller.take_tick_lock(store, "sw", held, 10000) is None


def test_bind_and_explicit_command_epoch_and_unbound_command(store):
    from scripts.swarm import lease

    unbound = commands.submit(store, "sw", "swarm", ["pause"])
    assert unbound["epoch"] == 0
    assert commands.bind(store, "sw", "home") is True
    assert commands.bind(store, "sw", "other") is False
    held = lease.current(store, "sw")
    sent = commands.submit(store, "sw", "swarm", ["pause"], epoch=held.epoch)
    assert sent["epoch"] == 1


def test_legacy_queued_command_is_stamped_with_current_epoch(store):
    import json

    from scripts.swarm import lease

    held = lease.acquire(store, "sw", "home")
    sent = commands.submit(store, "sw", "swarm", ["pause"])
    row = dict(sent)
    del row["epoch"]
    store.redis.hset(store.key("sw", "commands"), sent["id"], json.dumps(row))
    assert lease.release(store, "sw", held)
    current = lease.acquire(store, "sw", "home")
    assert current.epoch == 2
    seen = []
    assert commands.consume(store, "sw", "home", lambda record: seen.append(dict(record)) or "") == [
        "control swarm acknowledged"
    ]
    assert seen[0]["epoch"] == 2
    assert seen[0]["state"] == "accepted"


def test_fenced_adapters_preserve_arguments_and_refuse_disabled_spawn(store):
    from types import SimpleNamespace

    from scripts.swarm import controller, lease
    from scripts.swarm.store import SwarmError

    held = lease.acquire(store, "sw", "home")
    calls = []
    config = store.config("sw")
    receiver = SimpleNamespace(
        has_capacity=lambda saved: False,
        spawn=lambda *args: calls.append(args) or "placed",
    )
    enabled = controller.FencedRuntime(store, "sw", held, receiver, "local")
    assert enabled.has_capacity(config) is False
    assert enabled.spawn(config, "eng", "one", {"id": "t"}) == "placed"
    assert calls[-1] == (config, "eng", "one", {"id": "t", "controller_epoch": 1})
    disabled = controller.FencedRuntime(store, "sw", held, receiver, "compose")
    with pytest.raises(SwarmError) as error:
        disabled.spawn(config, "eng", "one", {"id": "t"})
    assert str(error.value) == "controller spawning is disabled in this deployment mode"


def test_tick_lock_detects_a_write_interleaved_with_acquisition(store, monkeypatch):
    import json

    from scripts.swarm import controller, lease

    held = lease.acquire(store, "sw", "home")
    pipeline = store.redis.pipeline
    value = json.dumps({"epoch": 1, "token": "other tick"})

    def interleaved_pipeline():
        pipe = pipeline()
        execute = pipe.execute

        def commit():
            store.redis.set(store.key("sw", "tick-lock"), value, px=180000)
            return execute()

        pipe.execute = commit
        return pipe

    monkeypatch.setattr(store.redis, "pipeline", interleaved_pipeline)
    assert controller.take_tick_lock(store, "sw", held, 10000) is None
    assert store.redis.get(store.key("sw", "tick-lock")) == value


def test_tick_lock_detects_a_lease_taken_over_during_acquisition(store, monkeypatch):
    from scripts.swarm import controller, fencing, lease
    from scripts.swarm.store import SwarmError

    held = lease.acquire(store, "sw", "home")
    real_for_store = fencing.state.for_store
    value = {"owner": "other", "epoch": 2, "expires_at": held.expires_at}
    raced = []

    def for_store(raced_store, bucket):
        states = real_for_store(raced_store, bucket)
        if raced:
            return states

        class Racing:
            def get(self, slug):
                raced.append(True)
                entry = states.get(slug)
                doc = fencing._decode(entry.value)
                doc["lease"] = value
                states.update(slug, fencing._encode(doc), entry.revision)
                return states.get(slug)

            def create(self, slug, raw):
                return states.create(slug, raw)

            def update(self, slug, raw, revision):
                return states.update(slug, raw, revision)

        return Racing()

    monkeypatch.setattr(fencing.state, "for_store", for_store)
    with pytest.raises(SwarmError, match=lease.STALE):
        controller.take_tick_lock(store, "sw", held, 10000)
    assert fencing.read(store, "sw")["lease"] == value


def test_run_once_passes_the_supplied_tick_interfaces(store, monkeypatch):
    from scripts.swarm import controller

    ledger, runtime, messenger = object(), object(), object()
    calls = []
    monkeypatch.setattr(cli, "run_tick", lambda *args, **kwargs: calls.append((args, kwargs)) or ["done"])
    monkeypatch.setattr(controller, "tickable", lambda reader, slug: reader is ledger)
    assert controller.run_once(store, ledger, runtime, messenger) == {"sw": ["done"]}
    assert calls == [((store, "sw", ledger, runtime, messenger), {"scheduled": True})]


def test_runtime_spawn_carries_epoch_to_launch_receiver(store, monkeypatch, tmp_path):
    from scripts.swarm import runtime
    from scripts.swarm.store import SwarmError

    receiver = runtime.HerdrRuntime(home=tmp_path, choose=lambda *_: ("claude", "open"))
    config = store.update("sw", repo=str(tmp_path))
    captured = []

    def launch(*args, **kwargs):
        captured.append(kwargs)
        raise SwarmError("launch reached")

    monkeypatch.setattr(receiver, "_launch", launch)
    with pytest.raises(SwarmError) as error:
        receiver.spawn(config, "eng", "one", {"id": "t", "title": "Work", "controller_epoch": 7})
    assert str(error.value) == "launch reached"
    assert captured[0]["controller_epoch"] == 7


def test_launch_receiver_accepts_the_current_epoch(store, monkeypatch, tmp_path):
    from types import SimpleNamespace

    from scripts.swarm import lease, runtime
    from scripts.swarm.store import SwarmError

    held = lease.acquire(store, "sw", "home")
    monkeypatch.setattr(runtime, "connect", lambda: store)

    def launch(*args, **kwargs):
        raise SwarmError("launch reached")

    receiver = runtime.HerdrRuntime(home=tmp_path, run=launch)
    config = SimpleNamespace(slug="sw", autonomy="delegate", compact_limit=0)
    with pytest.raises(SwarmError) as error:
        receiver._launch(
            config, "eng", "t", "one", ["--dir", "/repo", "--agent", "claude"], controller_epoch=held.epoch
        )
    assert str(error.value) == "launch reached"


@pytest.mark.parametrize(
    ("mode", "member_url", "member", "expected"),
    [
        ("compose", "rediss://hive:6379/0", "m1", "m1"),
        ("local", "rediss://hive:6379/0", "m1", "home"),
        ("compose", "", "m1", "home"),
        ("compose", "rediss://hive:6379/0", "", "home"),
    ],
)
def test_a_joined_member_beats_under_its_member_id_only_when_it_uses_the_member_redis(
    monkeypatch, mode, member_url, member, expected
):
    monkeypatch.delenv("AGENTIHOOKS_SWARM_REDIS_URL", raising=False)
    monkeypatch.setenv("SWARM_HIVE_ID", "home")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", member)
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", mode)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", member_url)

    assert commands.hive_id() == expected


def test_publish_hands_the_tick_view_to_the_status_report(store, monkeypatch):
    seen = []
    monkeypatch.setattr(command_runner, "status_report", lambda *args: seen.append(args) or {})

    def view(url):
        return None

    command_runner.publish(store, "sw", {"tasks": []}, view)
    command_runner.publish(store, "sw", {"tasks": []})
    command_runner.publish(store, "sw", {"tasks": []}, view, [{"kind": "found"}])
    assert seen == [
        (store, "sw", {"tasks": []}, None, view, None, commands.TRANSFERS_PUBLISHED),
        (store, "sw", {"tasks": []}, None, None, None, commands.TRANSFERS_PUBLISHED),
        (store, "sw", {"tasks": []}, None, view, [{"kind": "found"}], commands.TRANSFERS_PUBLISHED),
    ]


def test_the_tick_status_publish_hands_the_found_health_findings_to_publish(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[object, ...]] = []
    monkeypatch.setattr(command_runner, "publish", lambda *args: seen.append(args))
    found = [{"kind": "stale"}]
    cli._publish_tick_status(store, "sw", {"tasks": []}, "view", None, found)
    assert seen == [(store, "sw", {"tasks": []}, "view", found)]
