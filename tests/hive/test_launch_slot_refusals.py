import json
import os
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest

from scripts import init_agent, install, session_bands
from scripts.events.config import SWARMS_ENV, BusConfig
from scripts.events.envelope import Envelope
from scripts.events.memory import open_bus
from scripts.hive import account_slots, daemon, lanes, registry
from scripts.hub import admission_seats, slots
from scripts.profiles import binding
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig

REFUSALS = ["No account slot available", "Account slot admission failed"]


def report(cap: int, sessions: int = 0, kind: str = "subscription", harness: str = "claude") -> dict[str, Any]:
    return {
        "slots": [{"harness": harness, "account": "a", "kind": kind, "cap": cap}],
        "sessions": {f"{harness}:a": sessions},
        "quota": {f"{harness}:a": {"observed_at": None}},
    }


@pytest.fixture
def hub(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.setenv(session_bands.HIVE_CEILING_ENV, "3")
    bus: Any = open_bus(BusConfig(scoped=True), clock=lambda: 1_000)
    slots.serve(bus, clock=lambda: 1_000)
    yield bus
    bus.close()


def member(bus: Any, hive: str, reading: dict[str, Any], **options: Any) -> account_slots.Remote:
    ask_hub = account_slots.asker(bus.for_swarm("rig"), "rig", hive)
    return account_slots.Remote(ask_hub, hive, lambda: reading, **options)


@pytest.mark.parametrize("kind", ["subscription", "interactive"])
@pytest.mark.feature("launch-slot-refusals")
def test_a_hive_with_a_smaller_ceiling_leaves_every_hive_the_ceiling_of_the_hub(hub: Any, kind: str) -> None:
    old, new = member(hub, "old", report(1, kind=kind)), member(hub, "new", report(20, kind=kind))
    assert [old.take("one", "claude"), new.take("two", "claude"), old.take("three", "claude")] == ["a", "a", "a"]
    assert new.take("four", "claude") is None


@pytest.mark.feature("launch-slot-refusals")
def test_a_hive_that_reports_the_account_spent_still_closes_it_for_every_hive(hub: Any) -> None:
    spent, new = member(hub, "old", report(0)), member(hub, "new", report(20))
    assert spent.take("one", "claude") is None
    assert new.take("two", "claude") is None


@pytest.mark.parametrize(("kind", "harness"), [("api", "claude"), ("subscription", "codex")])
@pytest.mark.feature("launch-slot-refusals")
def test_an_account_outside_the_claude_logins_keeps_its_own_cap(hub: Any, kind: str, harness: str) -> None:
    hive = member(hub, "one", report(1, kind=kind, harness=harness))
    assert hive.take("one", harness) == "a"
    assert hive.take("two", harness) is None


@pytest.mark.feature("launch-slot-refusals")
def test_a_hive_takes_over_the_ceiling_the_hub_answers_its_heartbeat_with(hub: Any) -> None:
    answer = member(hub, "one", report(1)).heartbeat(report(1), {})
    environ = {session_bands.HIVE_CEILING_ENV: "12"}
    session_bands.adopt_ceiling(environ, answer)
    assert session_bands.hive_ceiling(environ) == 3


@pytest.mark.parametrize("answer", [None, {}, {session_bands.HIVE_CEILING_ENV: "many"}])
@pytest.mark.feature("launch-slot-refusals")
def test_a_heartbeat_answer_without_a_ceiling_leaves_the_hive_its_own(answer: object) -> None:
    environ = {session_bands.HIVE_CEILING_ENV: "12"}
    session_bands.adopt_ceiling(environ, answer)
    assert environ == {session_bands.HIVE_CEILING_ENV: "12"}


def admitted_by_a_hub_of(rig: SimpleNamespace, ceiling: int) -> Any:
    with patch.dict(os.environ, {session_bands.HIVE_CEILING_ENV: str(ceiling)}):
        return rig.admitter.admit(SLUG, ask())


@pytest.mark.feature("launch-slot-refusals")
def test_a_hive_takes_over_the_ceiling_of_the_hub_with_the_admission_it_launches_from(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(session_bands.HIVE_CEILING_ENV, "12")
    bus: Any = open_bus(BusConfig(scoped=True))
    slots.serve(bus, admitter=Mock(admit=lambda slug, request: admitted_by_a_hub_of(rig, 20)))
    offer = Envelope("ready:t1", "task.ready", SLUG, "task", "t1", 0, 9, "readiness", {"lane": "eng"})
    try:
        request: Any = lanes.LaneTasks(bus, "hive-a", rig.store.config).request(offer)
    finally:
        bus.close()
    assert request.name == rig.store.claimant(SLUG, "t1")
    cap = session_bands.worker_cap(50.0, os.environ)
    assert cap == 20


@pytest.mark.feature("launch-slot-refusals")
def test_a_repeated_admission_answers_the_ceiling_the_hub_runs_with_now_and_stores_none(rig: SimpleNamespace) -> None:
    first, again = admitted_by_a_hub_of(rig, 20), admitted_by_a_hub_of(rig, 30)
    assert first["name"] == again["name"]
    assert [answer[session_bands.HIVE_CEILING_ENV] for answer in (first, again)] == [20, 30]
    stored = json.loads(rig.store.redis.get(rig.store.key(SLUG, "spoke-admission", "t1", "0")))
    assert session_bands.HIVE_CEILING_ENV not in stored


@pytest.mark.feature("launch-slot-refusals")
def test_a_held_offer_answers_only_why_it_is_held(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rig.admitter, "_outdated", lambda hive: "an older release")
    assert admitted_by_a_hub_of(rig, 20) == {"held": "an older release"}


@pytest.mark.feature("launch-slot-refusals")
def test_the_published_heartbeat_hands_its_answer_back(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import factory

    monkeypatch.setenv(SWARMS_ENV, "rig")
    monkeypatch.setattr(BusConfig, "from_environ", lambda: BusConfig(backend="nats"))
    monkeypatch.setattr(factory, "open_bus", lambda config: hub.for_swarm("rig"))
    assert account_slots.publish("one", report(1), {"executions": {}}) == {session_bands.HIVE_CEILING_ENV: 3}


@pytest.mark.feature("launch-slot-refusals")
def test_a_launching_pane_reports_the_newest_cap_another_hive_published(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import account_sessions
    from scripts.swarm import store
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    now = int(time.time() * 1000)
    published = [{"harness": "claude", "account": "a", "kind": "subscription", "cap": 20}]
    redis.set(f"{registry.key('other')}:quota", json.dumps({"claude:a": {"observed_at": now / 1000}}))
    monkeypatch.setattr(registry, "hives", lambda client: [{"id": "other", "heartbeat_at": now, "slots": published}])
    monkeypatch.setattr(account_sessions, "local_processes", dict)
    monkeypatch.setattr(daemon, "observe", lambda **kwargs: report(0))
    monkeypatch.setattr(daemon, "_executions", lambda *args: {})
    monkeypatch.setattr(store, "connect", lambda: SimpleNamespace(redis=redis))
    assert account_slots._reading("one")["slots"][0]["cap"] == 20


@pytest.mark.parametrize(("sessions", "free"), [(2, True), (3, False)])
@pytest.mark.feature("launch-slot-refusals")
def test_the_hub_offers_a_hive_only_the_account_seat_its_slot_would_grant(hub: Any, sessions: int, free: bool) -> None:
    busy = member(hub, "busy", report(20, sessions=sessions))
    busy.heartbeat(report(20, sessions=sessions), {})
    asking = report(1)["slots"]
    assert admission_seats.available(asking, ("claude",), 1_000, lambda: hub.state("account-slots")) is free
    assert (member(hub, "idle", report(1)).take("next", "claude") == "a") is free


def unanswered(times: int, clock: list[int]) -> Mock:
    def answer(request: dict[str, Any]) -> str:
        clock[0] += account_slots.REQUEST_TIMEOUT_MS
        if asked.call_count <= times:
            raise TimeoutError("request to 'slots.rig.one' timed out after 10000 ms")
        return "a"

    asked = Mock(side_effect=answer)
    return asked


def patient(asked: Mock, clock: list[int], until_ms: int) -> account_slots.Remote:
    def sleep(seconds: float) -> None:
        clock[0] += int(seconds * 1000)

    return account_slots.Remote(asked, "one", lambda: report(1), until_ms, lambda: clock[0], sleep)


@pytest.mark.feature("launch-slot-refusals")
def test_a_launch_asks_again_after_an_unanswered_request_until_the_hub_answers() -> None:
    clock = [0]
    asked = unanswered(3, clock)
    assert patient(asked, clock, 270_000).take("execution", "claude", "a") == "a"
    assert asked.call_count == 4
    assert len({json.dumps(call.args[0], sort_keys=True) for call in asked.call_args_list}) == 1


@pytest.mark.feature("launch-slot-refusals")
def test_a_launch_gives_up_only_once_its_own_deadline_has_passed() -> None:
    clock = [0]
    asked = unanswered(1_000, clock)
    with pytest.raises(account_slots.Unavailable, match="^Account slot admission failed$"):
        patient(asked, clock, 60_000).launch("execution", "claude", "a", lambda account: account)
    assert 60_000 - account_slots.RETRY_MS <= clock[0] <= 60_000 + account_slots.REQUEST_TIMEOUT_MS


@pytest.mark.feature("launch-slot-refusals")
def test_a_launch_without_a_deadline_asks_once_and_a_refusal_is_never_asked_again() -> None:
    clock = [0]
    asked = unanswered(1, clock)
    with pytest.raises(TimeoutError):
        patient(asked, clock, 0).take("execution", "claude", "a")
    refused = Mock(side_effect=account_slots.Unavailable("refused"))
    with pytest.raises(account_slots.Unavailable, match="^refused$"):
        patient(refused, clock, 270_000).take("execution", "claude", "a")
    assert (asked.call_count, refused.call_count) == (1, 1)


@pytest.mark.feature("launch-slot-refusals")
def test_the_slot_request_of_a_pane_keeps_to_the_launch_deadline_and_the_agent_never_sees_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.events import factory

    seen: list[int] = []
    bus = Mock()
    bus.request.return_value = b'{"ok": true, "result": null}'
    monkeypatch.setattr(BusConfig, "from_environ", lambda: BusConfig(backend="nats"))
    monkeypatch.setattr(factory, "open_bus", lambda config: bus)

    def take(self: account_slots.Remote, *args: Any, **options: Any) -> str:
        seen.append(self.until_ms)
        return "a"

    monkeypatch.setattr(account_slots.Remote, "take", take)
    env = {
        account_slots.HIVE_ENV: "one",
        account_slots.EXECUTION_ENV: "execution",
        account_slots.UNTIL_ENV: "270000",
        SWARMS_ENV: "rig",
    }
    child = account_slots.execute("claude", "a", env, lambda child: child)
    assert seen == [270_000]
    acknowledgement = json.loads(bus.request.call_args.args[1])
    assert acknowledgement["op"] == "seated"
    assert acknowledgement["execution"] == "execution"
    bus.request.assert_called_once()
    bus.close.assert_called_once()
    assert child == {SWARMS_ENV: "rig"}
    assert account_slots.execute("claude", "a", {account_slots.UNTIL_ENV: "1"}, lambda child: child) == {}


@pytest.mark.feature("launch-slot-refusals")
def test_the_pane_gets_the_launch_deadline_and_the_ceiling_of_its_hive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(init_agent.time, "monotonic", lambda: 5.0)
    monkeypatch.setattr(init_agent.time, "time", lambda: 100.0)
    until = init_agent.LaunchDeadline(270.0).until_ms()
    assert until == 370_000
    exported = init_agent._binding_export(
        {account_slots.UNTIL_ENV: str(until), session_bands.HIVE_CEILING_ENV: "20", "OTHER": "x"}
    )
    assert exported == f"export {account_slots.UNTIL_ENV}=370000\nexport {session_bands.HIVE_CEILING_ENV}=20\n"


def pending(tmp_path: Path) -> Path:
    path = tmp_path / "profile.json"
    path.write_text(json.dumps({"profile": "engineer", "harness": "claude", "state": "pending"}))
    return path


ROUTES = {
    "claude-ai": "scripts.routing.claude_ai",
    "interactive": "scripts.routing.interactive",
    "native-default": "scripts.routing.native_default",
    "master-login": "scripts.master_claude_login",
}


@pytest.mark.parametrize("reason", REFUSALS)
@pytest.mark.parametrize("route", [*ROUTES, "named"])
@pytest.mark.feature("launch-slot-refusals")
def test_a_refused_slot_ends_every_claude_launch_as_a_routing_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    route: str,
    reason: str,
) -> None:
    from scripts import claude_quota_balancer as balancer
    from scripts.routing import bare

    refuse = Mock(side_effect=account_slots.Unavailable(reason))
    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda _: tmp_path / "quota.json")
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/opt/{name}")
    monkeypatch.setattr(bare, "launch_routed", refuse)
    decision = balancer.RouteDecision(balancer.Credential("AH_CC_TOKEN_a", "value"), None, "forced", 0, 1)
    monkeypatch.setattr(balancer, "forced", lambda *args: decision)
    for module in ROUTES.values():
        monkeypatch.setattr(f"{module}.launch_claude", refuse)
    written, profile = tmp_path / "route", pending(tmp_path)
    monkeypatch.setenv(binding.REPORT, str(profile))
    with pytest.raises(SystemExit) as ended:
        install.cmd_claude(["--route", route, "--agentihooks-report", str(written)])
    assert ended.value.code == 3
    refuse.assert_called_once()
    assert f"agentihooks: {reason}" in capsys.readouterr().err.splitlines()
    assert written.read_text().splitlines() == ["status=failed", f"error={reason}"]
    with pytest.raises(ValueError, match=f"^{reason}$"):
        binding.wait(profile, 1)


@pytest.mark.feature("launch-slot-refusals")
def test_a_refused_slot_ends_the_bare_launch_a_closed_router_falls_back_to(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import claude_quota_balancer as balancer
    from scripts.routing import launch_preference

    monkeypatch.setattr(install, "_load_claude_runtime_env", lambda: None)
    monkeypatch.setattr("scripts.claude_quota_balancer._cache_path", lambda _: tmp_path / "quota.json")
    monkeypatch.setattr(install.shutil, "which", lambda name: f"/opt/{name}")
    monkeypatch.setattr(launch_preference, "resolve", lambda *args: "")
    monkeypatch.setattr(launch_preference, "remember_if", Mock())
    monkeypatch.setattr(balancer, "select_launch_credential", Mock(side_effect=balancer.RoutingError("pool closed")))
    refuse = Mock(side_effect=account_slots.Unavailable(REFUSALS[0]))
    monkeypatch.setattr(account_slots, "execute", refuse)
    written, profile = tmp_path / "route", pending(tmp_path)
    monkeypatch.setenv(binding.REPORT, str(profile))
    with pytest.raises(SystemExit) as ended:
        install.cmd_claude(["--agentihooks-report", str(written)])
    assert ended.value.code == 3
    assert refuse.call_args.args[:2] == ("claude", "unrouted")
    assert capsys.readouterr().err.splitlines()[-1] == f"agentihooks: {REFUSALS[0]}"
    assert written.read_text().splitlines() == ["status=failed", f"error={REFUSALS[0]}"]
    with pytest.raises(ValueError, match=f"^{REFUSALS[0]}$"):
        binding.wait(profile, 1)


@pytest.mark.feature("launch-slot-refusals")
def test_the_exit_of_the_pane_keeps_the_slot_refusal_its_launch_named(tmp_path: Path) -> None:
    from scripts import session_exit

    environ = {binding.REPORT: str(pending(tmp_path))}
    binding.refuse_launch(environ, REFUSALS[0])
    session_exit.fail_pending_canary(3, "claude", environ)
    with pytest.raises(ValueError, match=f"^{REFUSALS[0]}$"):
        binding.wait(Path(environ[binding.REPORT]), 1)
    binding.refuse_launch({}, "no report")
    binding.refuse_launch({binding.REPORT: str(tmp_path / "gone")}, "no file")


@pytest.mark.parametrize("reason", REFUSALS)
@pytest.mark.feature("launch-slot-refusals")
def test_a_refused_slot_ends_a_codex_launch_as_a_routing_refusal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], reason: str
) -> None:
    from scripts import codex_router

    account = codex_router.CodexAccount("a")
    monkeypatch.setattr(codex_router, "_own_command", lambda *args: None)
    monkeypatch.setattr(codex_router, "_route", lambda *args: (account, "forced", 0, 1))
    monkeypatch.setattr(codex_router, "credential", lambda found, environ: found)
    monkeypatch.setattr(codex_router, "child_environment", lambda found, environ: dict(environ))
    monkeypatch.setattr("scripts.deps_preflight.refresh_codex_wrapper", lambda name: None)
    monkeypatch.setattr(account_slots, "execute", Mock(side_effect=account_slots.Unavailable(reason)))
    written, profile = tmp_path / "route", pending(tmp_path)
    environ = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], binding.REPORT: str(profile)}
    assert codex_router.main(["--route", "a", "--agentihooks-report", str(written)], environ=environ) == 3
    assert f"agentihooks codex: {reason}" in capsys.readouterr().err.splitlines()
    assert written.read_text().splitlines() == ["status=failed", f"error={reason}"]
    with pytest.raises(ValueError, match=f"^{reason}$"):
        binding.wait(profile, 1)


@pytest.mark.parametrize("reason", REFUSALS)
@pytest.mark.feature("launch-slot-refusals")
@pytest.mark.parametrize("route", ["", "codex-session launch refused: app-server could not start: "])
def test_neither_slot_refusal_steers_the_task_off_its_harness(rig: SimpleNamespace, route: str, reason: str) -> None:
    said = f"agentihooks init-agent: {route}{reason}"
    rig.admitter.admit(SLUG, ask())
    assert rig.admitter.failed(SLUG, ask(harness="claude", reason=said)) is True
    assert rig.store.launch_failures(SLUG).get("t1", "") == said
    assert rig.store.failed_harness(SLUG, "t1") == ""
