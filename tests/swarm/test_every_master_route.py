"""Every Claude master, front door or backend, launches and resumes on the claude ai login and never on a token."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import front_door_route
from scripts.swarm import resume, runtime
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord
from tests.swarm.test_runtime import _passed, _resuming, validated

FLAGS = ["--route", "worker", "--agentihooks-fallback-bare", "--model", "opus"]
BACKEND = ["master-2@proof", "master-3@proof"]


def _runner(
    tmp_path: Path, choose: Callable[..., tuple[str, str]], lane: str = "master"
) -> tuple[HerdrRuntime, SimpleNamespace, list[list[str]]]:
    seen: list[list[str]] = []

    def run(argv: list[str], **kwargs: object) -> SimpleNamespace:
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    config = SimpleNamespace(
        slug="proof",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={lane: {"agent": "claude"}},
        autonomy="delegate",
    )
    return HerdrRuntime(home=tmp_path, run=run, choose=choose), config, seen


def _no_token(*_: object) -> tuple[str, str]:
    pytest.fail("a master asked for a token account")


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize("name", ["master 1 · rig", "master 2 · rig", "master 3 · rig", "master@a1b2c3-0002", "boss"])
def test_every_named_claude_launch_under_the_master_profile_takes_the_login(name: str) -> None:
    assert front_door_route.check("master", name, FLAGS) == ["--route", "claude-ai", "--model", "opus"]


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize(
    ("profile", "name", "harness"),
    [
        ("master", "slave@a1b2c3-0002", "claude"),
        ("master", "slave-2@a1b2c3-0003", "claude"),
        ("master", "", "claude"),
        ("engineer", "master 2 · rig", "claude"),
        ("master", "master 2 · rig", "codex"),
    ],
)
def test_a_slave_an_unnamed_launch_another_profile_and_codex_keep_their_route(
    profile: str, name: str, harness: str
) -> None:
    assert front_door_route.check(profile, name, FLAGS, harness) == FLAGS


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize("ordered", [{}, {"route_kind": "subscription"}, {"route_kind": "api"}])
@pytest.mark.parametrize("seat", BACKEND)
def test_a_backend_master_spawns_on_the_login_whatever_route_its_task_orders(
    tmp_path: Path, seat: str, ordered: dict[str, str]
) -> None:
    runner, config, seen = _runner(tmp_path, _no_token)
    placed = runner.spawn(config, "master", "master@a1b2c3-0002", {"id": "master", "seat": seat, **ordered})
    assert _passed(seen[0])[:2] == ["--route", "claude-ai"]
    assert (placed.route_kind, placed.desired_route_kind) == ("interactive", "interactive")
    number = seat.removeprefix("master-").removesuffix("@proof")
    assert placed.remote_control == {"state": "on", "detail": f"master {number} · proof"}


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize("handoff", [False, True])
@pytest.mark.parametrize("seat", ["master@proof", *BACKEND])
def test_a_spent_declared_account_never_moves_a_master_to_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str, handoff: bool
) -> None:
    from scripts.routing import master_account
    from scripts.swarm.capacity import Account

    declared = {"claude": master_account.MasterAccount("claude", "main")}
    monkeypatch.setattr(master_account, "load", lambda environ: declared)
    runner, config, seen = _runner(tmp_path, _no_token)
    runner._quota_accounts = [
        Account("claude", "main", "CLOSED", 0, None, 1.0, 0),
        Account("claude", "open", "OPEN", 0, None, 60.0, 6),
    ]
    task: dict[str, Any] = {"id": "master", "seat": seat}
    if handoff:
        launch = {"profile": "master", "harness": "claude", "account": "main", "model": "opus", "effort": "high"}
        task |= {"handoff": "Continue the master task.", "handoff_envelope": {"reason": "quota", "launch": launch}}
    placed = runner.spawn(config, "master", "master@a1b2c3-0002", task)
    assert _passed(seen[0])[:2] == ["--route", "claude-ai"]
    assert placed.route_kind == "interactive"
    assert [row.sessions for row in runner._quota_accounts] == [0, 0]


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize(("stored", "harness"), [({1: "home"}, "claude"), ({}, "codex")])
@pytest.mark.parametrize("seat", ["master@proof", *BACKEND])
def test_a_master_with_no_harness_named_runs_claude_only_where_a_login_is_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str, stored: dict[int, str], harness: str
) -> None:
    from scripts import master_claude_login
    from scripts.profiles import plugins

    monkeypatch.setattr(master_claude_login, "logins", lambda: stored)
    monkeypatch.setattr(plugins, "claude_only", lambda name: False)
    runner, config, seen = _runner(tmp_path, lambda *_: ("codex", "requested"))
    config.lanes = {"master": {}}
    placed = runner.spawn(config, "master", "master@a1b2c3-0002", {"id": "master", "seat": seat})
    assert placed.harness == harness
    assert ("claude-ai" in _passed(seen[0])) is bool(stored)


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize(
    ("lane", "name", "seat"),
    [("eng", "engineer@a1b2c3-0002", "eng-1@proof"), ("slave", "slave@a1b2c3-0002", "slave@proof")],
)
def test_a_quota_handoff_leaves_a_launch_bound_to_the_login_where_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lane: str, name: str, seat: str
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: "main"})
    monkeypatch.setattr(master_claude_login, "drained", lambda account, now: False)
    runner, config, seen = _runner(tmp_path, _no_token, lane)
    monkeypatch.setattr(runner, "_quota_transfer", lambda *_: pytest.fail("a login launch was moved for quota"))
    launch = {"profile": "master", "harness": "claude", "account": "main", "model": "opus", "effort": "high"}
    task: dict[str, Any] = {"id": lane, "title": "proof", "seat": seat, "launch_assignment": launch}
    task |= {"handoff": "Continue.", "handoff_envelope": {"reason": "quota", "launch": launch}}
    placed = runner.spawn(config, lane, name, task)
    assert _passed(seen[0])[:2] == ["--route", "claude-ai"]
    assert placed.route_kind == "interactive"


@pytest.mark.feature("every-master-claude-ai-route")
def test_a_master_profile_on_another_lane_resumes_on_the_login(tmp_path: Path) -> None:
    runner, config, agent, seen = _resuming(tmp_path, "c0ffee", "claude")
    placed = runner.resume(config, replace(agent, profile="master", route_kind="subscription"), "resume")
    assert _passed(seen["runs"][0])[:2] == ["--route", "claude-ai"]
    assert placed.route_kind == "interactive"


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize("seat", ["master@proof", *BACKEND])
def test_a_master_with_no_open_account_still_starts_on_the_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seat: str
) -> None:
    from scripts import master_claude_login
    from scripts.profiles import plugins

    monkeypatch.setattr(master_claude_login, "logins", lambda: {})
    monkeypatch.setattr(plugins, "claude_only", lambda name: False)
    runner, config, seen = _runner(tmp_path, lambda *_: ("", "no account is open"))
    config.lanes = {"master": {}}
    placed = runner.spawn(config, "master", "master@a1b2c3-0002", {"id": "master", "seat": seat})
    assert _passed(seen[0])[:2] == ["--route", "claude-ai"]
    assert (placed.harness, placed.route_kind) == ("claude", "interactive")


@pytest.mark.feature("every-master-claude-ai-route")
def test_no_other_lane_gets_a_harness_it_was_not_given() -> None:
    asked = cast(Any, runtime)
    assert (asked._unchosen("eng"), asked._login_harness("eng", {})) == ("", "")


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize("profile", ["master", "engineer"])
@pytest.mark.parametrize("seat", BACKEND)
def test_a_backend_master_recorded_on_a_token_resumes_on_the_login(tmp_path: Path, seat: str, profile: str) -> None:
    runner, config, agent, seen = _resuming(tmp_path, "c0ffee", "claude")
    config.slug = "proof"
    recorded = replace(
        agent,
        lane="master",
        task="master",
        profile=profile,
        seat=seat,
        account="worker",
        route_kind="subscription",
        desired_route_kind="",
    )
    placed = runner.resume(config, recorded, "resume")
    assert _passed(seen["runs"][0])[:2] == ["--route", "claude-ai"]
    assert (placed.route_kind, placed.desired_route_kind) == ("interactive", "interactive")


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize(("room", "reason"), [(True, ""), (False, "no free stored master login slot")])
def test_a_backend_master_reopens_only_while_a_stored_login_has_room(
    monkeypatch: pytest.MonkeyPatch, room: bool, reason: str
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "free", lambda name: ["second"])
    monkeypatch.setattr(master_claude_login, "drained", lambda account, now: not room)
    record = AgentRecord(
        "master@a1b2c3-0002",
        "master",
        "master",
        harness="claude",
        profile="master",
        seat="master-2@proof",
        account="worker",
        conversation_id="c0ffee",
    )
    found = resume.blocker(record, "/wt", lambda _: True, lambda *_: room is False)
    assert found.startswith(reason) and bool(found) is not room


@pytest.mark.feature("every-master-claude-ai-route")
@pytest.mark.parametrize(("holder", "chosen"), [("master@a1b2c3-0002", "_front"), ("", "prepare")])
def test_only_a_launch_with_an_agent_name_claims_the_master_slot(
    monkeypatch: pytest.MonkeyPatch, holder: str, chosen: str
) -> None:
    from scripts import install
    from scripts.routing import claude_ai

    environ = {"AGENTIHOOKS_PROFILE": "master", **({"AGENTIHOOKS_AGENT_NAME": holder} if holder else {})}
    paths = {name: Mock(return_value=(environ, "shared", 2)) for name in ("_front", "prepare")}
    for name, path in paths.items():
        monkeypatch.setattr(claude_ai, name, path)
    monkeypatch.setattr("scripts.hive.account_slots.execute", Mock())
    monkeypatch.setattr(install, "_write_route_report", Mock())
    claude_ai.launch_claude("claude", ["--name", "master 2 · rig"], environ, "")
    assert [name for name, path in paths.items() if path.called] == [chosen]


@pytest.mark.feature("every-master-claude-ai-route")
def test_a_live_backend_master_on_no_stored_login_fails_the_live_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts import master_claude_login, terminate_agent
    from scripts.feature_checks import front_door_login

    name = "master@a1b2c3-0002"
    monkeypatch.setattr(master_claude_login, "logins", lambda: {})
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [SimpleNamespace(name=name)])
    record = AgentRecord(
        name, "master", "master", harness="claude", state="working", seat="master-2@proof", account="worker"
    )
    store: Any = SimpleNamespace(
        slugs=lambda: ["proof"], config=lambda slug: SimpleNamespace(state="running"), agents=lambda slug: [record]
    )
    assert front_door_login.main(store) == 1
    assert f"FAIL: proof master {name} runs on no stored claude ai login" in capsys.readouterr().out
