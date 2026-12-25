import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm.tick import Placed, placed_record
from tests.swarm.test_runtime import _passed, _resuming, validated


@pytest.fixture(autouse=True)
def native_status(monkeypatch):
    from scripts.routing import native_login

    monkeypatch.setattr(native_login, "check", lambda *_: {"loggedIn": True, "authMethod": "claude.ai"})


@pytest.mark.parametrize("kind", ["subscription", "interactive", "api"])
def test_route_kind_persists_and_legacy_records_default_to_subscription(kind):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    agent = AgentRecord("agent", "master", "master", route_kind=kind)
    store.put_agent("proof", agent)
    assert store.agents("proof")[0].route_kind == kind
    raw = json.loads(store.redis.hget(store.key("proof", "agents"), "agent"))
    del raw["route_kind"]
    store.redis.hset(store.key("proof", "agents"), "agent", json.dumps(raw))
    assert store.agents("proof")[0].route_kind == "subscription"


def test_placement_copies_interactive_route_kind_to_the_persisted_record():
    agent = placed_record(AgentRecord("agent", "master", "master"), Placed("pane", "claude", route_kind="interactive"))
    assert agent.route_kind == "interactive"


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_resume_preserves_interactive_route_when_the_account_also_has_a_token(tmp_path, harness):
    runtime, config, agent, seen = _resuming(tmp_path, "c0ffee", harness)
    agent = replace(agent, route_kind="interactive")
    placed = runtime.resume(config, agent, "resume")
    passed = _passed(seen["runs"][0])
    assert passed[passed.index("--route") + 1] == "interactive"
    assert placed.route_kind == "interactive"


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_spawn_preserves_explicit_interactive_route_kind(tmp_path, harness):
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: (harness, "requested"))
    config = SimpleNamespace(
        slug="proof",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"master": {"agent": harness}},
        autonomy="delegate",
    )
    placed = runtime.spawn(
        config,
        "master",
        "agent",
        {"id": "master", "title": "proof", "seat": "master-2@proof", "route_kind": "interactive"},
    )
    passed = _passed(seen[0])
    assert passed[passed.index("--route") + 1] == "interactive"
    assert placed.route_kind == "interactive"


@pytest.mark.parametrize("account,kind", [("api", "api"), ("slug", "subscription")])
def test_spawn_records_the_api_route_kind_from_the_launch_report(tmp_path, account, kind):
    def run(argv, **kwargs):
        output = f"status=started\nroute_status=routed\naccount={account}\n"
        return SimpleNamespace(returncode=0, stdout=validated(argv, output), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "requested"))
    config = SimpleNamespace(
        slug="proof",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"master": {"agent": "claude"}},
        autonomy="delegate",
    )
    placed = runtime.spawn(
        config,
        "master",
        "agent",
        {"id": "master", "title": "proof", "seat": "master-2@proof", "route_kind": "subscription"},
    )
    assert placed.account == account
    assert placed.route_kind == kind


@pytest.mark.parametrize("has_quota", [False, True])
@pytest.mark.parametrize("kind", ["interactive", "subscription", "api"])
def test_only_interactive_spawn_skips_subscription_quota(tmp_path, has_quota, kind):
    from scripts import agent_choice

    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", agent_choice.ALL_FULL))
    if has_quota:
        runtime._quota_accounts = []
    config = SimpleNamespace(
        slug="proof",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"master": {"agent": "claude"}},
        autonomy="delegate",
    )
    task = {"id": "master", "title": "proof", "seat": "master-2@proof", "route_kind": kind}
    if kind != "interactive":
        from scripts.swarm.tick import SpawnError

        with pytest.raises(SpawnError):
            runtime.spawn(config, "master", "agent", task)
        assert not seen
        return
    placed = runtime.spawn(config, "master", "agent", task)
    assert placed.route_kind == "interactive"
    assert _passed(seen[0])[:2] == ["--route", "interactive"]


@pytest.mark.parametrize("handoff", [False, True])
def test_a_master_successor_leaves_the_spent_reserved_account_for_an_open_one(tmp_path, monkeypatch, handoff):
    from scripts.routing import master_account
    from scripts.swarm.capacity import Account

    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    declared = {"claude": master_account.MasterAccount("claude", "main")}
    monkeypatch.setattr(master_account, "load", lambda environ: declared)
    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "requested"))
    runtime._quota_accounts = [
        Account("claude", "main", "OPEN", 0, 90.0, 3.0, 6),
        Account("claude", "open", "OPEN", 0, 90.0, 60.0, 6),
    ]
    config = SimpleNamespace(
        slug="proof",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"master": {"agent": "claude"}},
        autonomy="delegate",
    )
    task = {"id": "master", "title": "proof", "seat": "master-2@proof"}
    if handoff:
        task["handoff"] = "Continue the master task after the quota handoff."
        task["handoff_envelope"] = {
            "reason": "quota",
            "launch": {"profile": "master", "harness": "claude", "account": "main", "model": "opus", "effort": "high"},
        }
    placed = runtime.spawn(config, "master", "agent", task)
    passed = _passed(seen[0])
    assert passed[passed.index("--route") + 1] == "open"
    assert placed.route_kind == "subscription"


@pytest.mark.feature("local-master-native-login-without-front-gate")
@pytest.mark.parametrize(
    "lane,harness,task,kind",
    [
        ("master", "claude", {"seat": "master-2@proof"}, "subscription"),
        ("master", "claude", {"seat": "master-3@proof"}, "subscription"),
        ("master", "claude", {"seat": "master@proof"}, "interactive"),
        ("master", "claude", {}, "interactive"),
        ("master", "", {"seat": "master@proof"}, "subscription"),
        ("master", "codex", {"seat": "master@proof"}, "subscription"),
        ("eng", "claude", {}, "subscription"),
        ("master", "claude", {"seat": "master@proof", "route_kind": "subscription"}, "interactive"),
        ("master", "claude", {"seat": "master-2@proof", "route_kind": "api"}, "api"),
        ("master", "claude", {"seat": "master-2@proof", "route_kind": "interactive"}, "interactive"),
    ],
)
def test_only_the_front_door_master_seat_takes_the_native_login_route(tmp_path, lane, harness, task, kind):
    runtime = HerdrRuntime(home=tmp_path, run=lambda *_, **__: pytest.fail("the route choice ran a command"))
    assert runtime._route_kind(lane, harness, task, "proof") == kind


@pytest.mark.feature("master-login-no-token")
@pytest.mark.parametrize(
    "stored,chosen,harness,kind",
    [
        ({}, "codex", "codex", "subscription"),
        ({}, "claude", "claude", "interactive"),
        ({1: "main"}, "codex", "claude", "interactive"),
    ],
)
def test_a_front_door_with_no_harness_set_takes_the_login_only_as_a_claude_master(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stored: dict[int, str],
    chosen: str,
    harness: str,
    kind: str,
) -> None:
    from scripts import agent_choice, master_claude_login

    def run(argv: list[str], **_: object) -> SimpleNamespace:
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    monkeypatch.setattr(master_claude_login, "logins", lambda: stored)
    reason = agent_choice.ALL_FULL if chosen == "claude" else "open"
    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: (chosen, reason))
    config = SimpleNamespace(
        slug="proof", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate"
    )
    placed = runtime.spawn(config, "master", "agent", {"id": "master", "title": "proof", "seat": "master@proof"})
    assert (placed.harness, placed.route_kind) == (harness, kind)


@pytest.mark.feature("slave-lane-quota-route-parity")
@pytest.mark.parametrize(
    "task,kind",
    [
        ({"seat": "slave@proof"}, "subscription"),
        ({"seat": "slave-2@proof"}, "subscription"),
        ({"seat": "slave@proof", "route_kind": "interactive"}, "interactive"),
    ],
)
def test_the_slave_lane_never_takes_the_native_login_route(tmp_path, task, kind):
    runtime = HerdrRuntime(home=tmp_path, run=lambda *_, **__: pytest.fail("the route choice ran a command"))
    assert runtime._route_kind("slave", "claude", task, "proof") == kind


@pytest.mark.feature("slave-lane-quota-route-parity")
@pytest.mark.parametrize("seat", ["slave@proof", "slave-2@proof"])
@pytest.mark.parametrize(("assigned", "effort"), [("xhigh", "high"), ("high", "high"), ("medium", "medium")])
def test_spawn_holds_the_slave_lane_to_its_own_effort_range(
    tmp_path: Path, seat: str, assigned: str, effort: str
) -> None:
    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "requested"))
    config = SimpleNamespace(
        slug="proof",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"slave": {"agent": "claude"}},
        autonomy="delegate",
    )
    assignment = {"harness": "claude", "profile": "slave", "model": "fable", "effort": assigned, "account": "acct-a"}
    runtime.spawn(
        config, "slave", "agent", {"id": "slave", "title": "proof", "seat": seat, "launch_assignment": assignment}
    )
    passed = _passed(seen[0])
    assert passed[passed.index("--effort") + 1] == effort


@pytest.mark.parametrize("handoff", [False, True])
def test_a_front_door_master_successor_leaves_the_closed_reserved_login_account_for_an_open_one(
    tmp_path, monkeypatch, handoff
):
    from scripts.routing import master_account
    from scripts.swarm.capacity import Account

    seen = []

    def run(argv, **kwargs):
        seen.append(argv)
        return SimpleNamespace(returncode=0, stdout=validated(argv, "status=started\nroute_status=routed\n"), stderr="")

    declared = {"claude": master_account.MasterAccount("claude", "main")}
    monkeypatch.setattr(master_account, "load", lambda environ: declared)
    runtime = HerdrRuntime(home=tmp_path, run=run, choose=lambda *_: ("claude", "requested"))
    runtime._quota_accounts = [
        Account("claude", "main", "CLOSED", 0, 96.0, 5.0, 6, reserved="workers", unreserved_cap=6),
        Account("claude", "open", "OPEN", 0, 95.0, 78.0, 6),
    ]
    config = SimpleNamespace(
        slug="proof",
        repo=str(tmp_path),
        code="a1b2c3",
        compact_limit=0,
        lanes={"master": {"agent": "claude"}},
        autonomy="delegate",
    )
    task = {"id": "master", "title": "proof", "seat": "master@proof"}
    if handoff:
        task["handoff"] = "Continue the master task after the quota handoff."
        task["handoff_envelope"] = {
            "reason": "quota",
            "launch": {"profile": "master", "harness": "claude", "account": "main", "model": "opus", "effort": "high"},
        }
    placed = runtime.spawn(config, "master", "agent", task)
    passed = _passed(seen[0])
    assert passed[passed.index("--route") + 1] == "claude-ai"
    assert placed.route_kind == "interactive"


@pytest.mark.parametrize(
    "rows,spent",
    [
        (
            [("main", 50.0, 6, "", None, "subscription", 90.0, "CLOSED"), ("open", 60.0, 6, "", None, "subscription")],
            True,
        ),
        ([("main", 60.0, 6, "", None, "subscription", 4.0), ("open", 60.0, 6, "", None, "subscription")], True),
        ([("main", 5.0, 6, "", None, "subscription"), ("open", 60.0, 6, "", None, "subscription")], True),
        ([("main", 5.5, 6, "", None, "subscription"), ("open", 60.0, 6, "", None, "subscription")], True),
        ([("main", 10.5, 6, "", None, "subscription"), ("open", 60.0, 6, "", None, "subscription")], False),
        ([("main", 50.0, 6, "workers", 6, "subscription"), ("open", 60.0, 6, "", None, "subscription")], False),
        ([("main", 3.0, 6, "", None, "subscription"), ("api", None, 4, "", None, "api")], False),
        ([("main", 3.0, 6, "", None, "subscription"), ("open", 60.0, 0, "workers", 6, "subscription")], True),
        ([("main", 3.0, 6, "", None, "subscription")], False),
        ([("open", 60.0, 6, "", None, "subscription")], False),
    ],
)
def test_the_declared_master_account_is_spent_at_the_handoff_warning_with_another_open_account(
    tmp_path, monkeypatch, rows, spent
):
    from scripts.routing import master_account
    from scripts.swarm.capacity import Account

    monkeypatch.setattr(
        master_account, "load", lambda environ: {"claude": master_account.MasterAccount("claude", "main")}
    )
    runtime = HerdrRuntime(home=tmp_path, run=lambda *a, **k: None, choose=lambda *_: ("claude", "requested"))
    runtime._quota_accounts = [
        Account("claude", name, state, 0, five, week, cap, kind=kind, reserved=reserved, unreserved_cap=unreserved)
        for name, week, cap, reserved, unreserved, kind, five, state in (
            row + (90.0, "OPEN")[len(row) - 6 :] for row in rows
        )
    ]
    assert runtime._master_account_spent() is spent


def test_an_unreadable_master_account_keeps_the_interactive_route(tmp_path, monkeypatch):
    from scripts.routing import master_account
    from scripts.storage.errors import StoreError
    from scripts.swarm.capacity import Account

    def load(environ):
        raise StoreError("down")

    monkeypatch.setattr(master_account, "load", load)
    runtime = HerdrRuntime(home=tmp_path, run=lambda *a, **k: None, choose=lambda *_: ("claude", "requested"))
    runtime._quota_accounts = [
        Account("claude", "main", "OPEN", 0, 90.0, 3.0, 6),
        Account("claude", "open", "OPEN", 0, 90.0, 60.0, 6),
    ]
    assert runtime._master_account_spent() is False
