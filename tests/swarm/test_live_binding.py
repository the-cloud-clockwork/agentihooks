import json
import socket
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import live_binding
from scripts.swarm.store import AgentRecord, RedisStore
from tests.swarm.test_tick import FakeLedger, FakeRuntime

EVENTS = (
    "SessionStart",
    "SessionEnd",
    "PreToolUse",
    "PostToolUse",
    "Stop",
    "UserPromptSubmit",
    "SubagentStart",
    "SubagentStop",
    "PreCompact",
    "PermissionRequest",
)


@pytest.fixture
def mounted(tmp_path):
    home = tmp_path / "engineer" / "claude"
    home.mkdir(parents=True)
    hooks = {event: [{"hooks": [{"type": "command", "command": "python3 -m hooks"}]}] for event in EVENTS}
    (home / "settings.json").write_text(json.dumps({"hooks": hooks}))
    agent = AgentRecord(
        "engineer",
        "eng",
        "one",
        harness="claude",
        profile="engineer",
        model="opus",
        effort="high",
        account="team",
        seat="eng-1@sw",
        pane_id="pane",
        profile_decision={"validation": {"home": str(home), "model": "opus", "effort": "high"}},
    )
    proc = tmp_path / "proc"
    root = proc / "42"
    root.mkdir(parents=True)
    (root / "comm").write_text("claude")
    (root / "cmdline").write_bytes(b"claude\0--model\0opus\0--effort\0high\0")
    (root / "environ").write_bytes(
        f"CLAUDE_CONFIG_DIR={home}\0AGENTIHOOKS_PROFILE=engineer\0AH_CC_TOKEN_team=private-value\0".encode()
    )
    return agent, proc, home


def _absent(hive: str) -> dict[str, object]:
    """The process difference a tick on this host records for a pane agent placed on the hive and seen absent."""
    return {
        "expected": True,
        "actual": False,
        "observer": socket.gethostname(),
        "owner": {"transport": "pane", "host": hive},
    }


def test_matching_process_facts_exclude_credential_values(mounted):
    agent, proc, home = mounted
    (home / ".agentihooks-render.json").write_text(json.dumps({"chain": ["engineer", "brain"], "overlays": ["brain"]}))
    facts = live_binding.read(agent, 42, proc)
    assert facts == {
        "harness": "claude",
        "home": str(home),
        "profile": "engineer",
        "model": "opus",
        "effort": "high",
        "account": "team",
        "hooks": True,
        "chain": ["engineer", "brain"],
        "overlays": ["brain"],
    }
    assert live_binding.compare(agent, facts) == {}
    assert "private-value" not in json.dumps(facts)


@pytest.mark.parametrize("field", ["harness", "home", "profile", "model", "effort", "account", "hooks"])
def test_each_field_mismatch_is_named(mounted, field):
    agent, proc, _ = mounted
    facts = live_binding.read(agent, 42, proc)
    facts[field] = False if field == "hooks" else "wrong"
    differences = live_binding.compare(agent, facts)
    assert list(differences) == [field]
    assert differences[field]["actual"] == facts[field]


@pytest.mark.parametrize(
    ("recorded", "observed", "differs"),
    [
        ("nestor-colt", "nestor_colt", False),
        ("nestor_colt", "nestor-colt", False),
        ("nestor-colt", "other_account", True),
    ],
)
def test_account_spellings_differing_only_in_separator_match(
    mounted: tuple, recorded: str, observed: str, differs: bool
) -> None:
    agent, proc, _ = mounted
    facts = {**live_binding.read(agent, 42, proc), "account": observed}
    differences = live_binding.compare(replace(agent, account=recorded), facts)
    assert differences == ({"account": {"expected": recorded, "actual": observed}} if differs else {})


@pytest.mark.parametrize("event", EVENTS)
def test_missing_lifecycle_hook_is_refused(mounted, event):
    agent, proc, home = mounted
    path = home / "settings.json"
    data = json.loads(path.read_text())
    del data["hooks"][event]
    path.write_text(json.dumps(data))
    assert live_binding.compare(agent, live_binding.read(agent, 42, proc)) == {
        "hooks": {"expected": True, "actual": False}
    }


@pytest.mark.parametrize("data", [{}, {"hooks": {}}, {"disableAllHooks": True}, {"hooks": {"SessionStart": []}}])
def test_missing_or_disabled_hooks_are_refused(mounted, data):
    agent, proc, home = mounted
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is False


def test_removed_hooks_are_read_again(mounted):
    agent, proc, home = mounted
    assert live_binding.read(agent, 42, proc)["hooks"] is True
    (home / "settings.json").unlink()
    assert live_binding.read(agent, 42, proc)["hooks"] is False


@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_the_rendered_profile_chain_is_read_from_the_home(mounted, harness):
    agent, proc, home = mounted
    data = {"chain": ["anton-base", "package:engineer", "engineer", "brain"], "overlays": ["brain"]}
    if harness == "codex":
        root = proc / "42"
        (root / "comm").write_text("codex")
        (root / "cmdline").write_bytes(b"codex\0--model\0gpt-6.1-sol\0")
        (root / "environ").write_bytes(f"CODEX_HOME={home}\0AGENTIHOOKS_PROFILE=engineer\0".encode())
        data = {"render": data, "operator": "digest"}
    (home / ".agentihooks-render.json").write_text(json.dumps(data))
    facts = live_binding.read(agent, 42, proc)
    assert facts["chain"] == ["anton-base", "package:engineer", "engineer", "brain"]
    assert facts["overlays"] == ["brain"]


def test_original_launch_model_remains_expected_after_telemetry_switch(mounted):
    agent, proc, _ = mounted
    switched = replace(agent, model="sonnet", effort="low")
    assert live_binding.compare(switched, live_binding.read(agent, 42, proc)) == {}
    assert live_binding.assignment(switched)["model"] == "opus"
    assert live_binding.assignment(switched)["effort"] == "high"


def test_missing_process_is_a_named_failure(mounted):
    agent, proc, _ = mounted
    assert live_binding.read(agent, 99, proc) == {"process": False}
    assert live_binding.compare(agent, {"process": False}) == {"process": {"expected": True, "actual": False}}


@pytest.mark.parametrize(
    ("expected", "observed", "differs"),
    [
        ("claude-opus-4-6", "opus", False),
        ("opus", "claude-opus-4-6", False),
        ("claude-opus-4-6", "claude-opus-4-6", False),
        ("claude-opus-4-6[1m]", "opus[1m]", False),
        ("opus[1m]", "claude-opus-4-6", False),
        ("claude-opus-4-5", "claude-opus-4-6", True),
        ("claude-opus-4-6", "sonnet", True),
        ("sonnet", "claude-opus-4-6", True),
    ],
)
def test_a_launch_alias_matches_the_full_model_id_both_ways(
    mounted: tuple[AgentRecord, Path, Path], expected: str, observed: str, differs: bool
) -> None:
    agent, proc, _ = mounted
    assigned = replace(
        agent, profile_decision={"validation": {**agent.profile_decision["validation"], "model": expected}}
    )
    facts = {**live_binding.read(agent, 42, proc), "model": observed}
    differences = live_binding.compare(assigned, facts)
    assert differences == ({"model": {"expected": expected, "actual": observed}} if differs else {})


def test_model_and_effort_require_native_flags(mounted):
    agent, proc, _ = mounted
    root = proc / "42"
    with (root / "environ").open("ab") as stream:
        stream.write(b"AGENTIHOOKS_RUN_MODEL=opus\0AGENTIHOOKS_RUN_EFFORT=high\0")
    (root / "cmdline").write_bytes(b"claude\0")
    facts = live_binding.read(agent, 42, proc)
    assert (facts["model"], facts["effort"]) == ("", "")
    assert live_binding.compare(agent, facts) == {}
    assert live_binding.unobserved(agent, facts) == {"model": "opus", "effort": "high"}
    unassigned = replace(agent, model="", profile_decision={"validation": {"home": facts["home"], "effort": "high"}})
    assert live_binding.unobserved(unassigned, facts) == {"effort": "high"}
    assert live_binding.unobserved(agent, {**facts, "model": "opus"}) == {"effort": "high"}


def test_codex_home_hooks_and_native_effort(mounted):
    agent, proc, home = mounted
    agent = replace(
        agent,
        harness="codex",
        model="gpt-6.1-sol",
        account="default",
        profile_decision={"validation": {"home": str(home), "model": "gpt-6.1-sol", "effort": "high"}},
    )
    root = proc / "42"
    (root / "comm").write_text("codex")
    (root / "environ").write_bytes(f"CODEX_HOME={home}\0AGENTIHOOKS_PROFILE=engineer\0".encode())
    (root / "cmdline").write_bytes(b'codex\0-m\0gpt-6.1-sol\0-c\0model_reasoning_effort="high"\0')
    (home / "settings.json").unlink()
    (home / "config.toml").write_text("[features]\nhooks = true\n")
    wrapper = home / "agentihooks-hook.sh"
    wrapper.touch()
    wrapper.chmod(0o700)
    hooks = {event: [{"hooks": [{"type": "command", "command": str(wrapper)}]}] for event in EVENTS}
    (home / "hooks.json").write_text(json.dumps({"hooks": hooks}))
    assert live_binding.compare(agent, live_binding.read(agent, 42, proc)) == {}
    (home / "config.toml").write_text("[features]\nhooks = false\n")
    assert live_binding.read(agent, 42, proc)["hooks"] is False


@pytest.fixture
def captured_codex(mounted, monkeypatch):
    from functools import partial

    from scripts import terminate_agent

    agent, proc, home = mounted
    capture = json.loads((Path(__file__).parents[1] / "fixtures" / "live_binding_codex.json").read_text())
    for row in capture["processes"]:
        root = proc / str(row["pid"])
        root.mkdir()
        for field in ("comm", "stat", "status"):
            (root / field).write_text(row[field])
        (root / "cmdline").write_bytes("\0".join(row["argv"]).encode())
        (root / "environ").write_bytes(b"")
    pid = capture["processes"][0]["pid"]
    root = proc / str(pid)
    (root / "environ").write_bytes(
        f"CODEX_HOME={home}\0AGENTIHOOKS_PROFILE=engineer\0AGENTIHOOKS_AGENT_NAME=engineer\0".encode()
    )
    (home / "config.toml").write_text("[features]\nhooks = true\n")
    (home / "hooks.json").write_text((home / "settings.json").read_text())
    agent = replace(
        agent,
        harness="codex",
        model="gpt-6.1-sol",
        account="default",
        conversation_id="conversation",
        profile_decision={"validation": {"pid": pid, "home": str(home), "model": "gpt-6.1-sol", "effort": "high"}},
    )
    registry = {"conversation": {"pid": pid, "name": agent.name, "status": "alive"}}
    monkeypatch.setattr(terminate_agent, "sessions", partial(terminate_agent.sessions, proc, registry, "local"))
    monkeypatch.setattr(live_binding, "read", partial(live_binding.read, proc=proc))
    return agent, root


@pytest.mark.parametrize(
    "condition, expected",
    [
        ("live", {}),
        ("missing", {"process": {"expected": True, "actual": False}}),
        ("zombie", {"process": {"expected": True, "actual": False}}),
        ("model", {"model": {"expected": "gpt-6.1-sol", "actual": "gpt-7"}}),
        ("effort", {"effort": {"expected": "high", "actual": "low"}}),
    ],
)
def test_captured_codex_process_matches_only_its_live_assigned_launch(captured_codex, condition, expected):
    from scripts.swarm.runtime import HerdrRuntime

    agent, root = captured_codex
    if condition == "missing":
        (root / "stat").unlink()
    elif condition == "zombie":
        (root / "stat").write_text((root / "stat").read_text().replace(") S ", ") Z "))
    elif condition == "model":
        (root / "cmdline").write_bytes((root / "cmdline").read_bytes().replace(b"gpt-6.1-sol", b"gpt-7"))
    elif condition == "effort":
        (root / "cmdline").write_bytes((root / "cmdline").read_bytes().replace(b"high", b"low"))
    facts = HerdrRuntime().bindings([agent])
    assert agent.name in facts
    assert live_binding.compare(agent, facts[agent.name]) == expected


def test_flagless_claude_session_reads_model_and_effort_from_its_home(mounted):
    agent, proc, home = mounted
    path = home / "settings.json"
    data = json.loads(path.read_text())
    path.write_text(json.dumps({**data, "model": "opus", "effortLevel": "high"}))
    (proc / "42" / "cmdline").write_bytes(b"claude\0")
    facts = live_binding.read(agent, 42, proc)
    assert (facts["model"], facts["effort"]) == ("opus", "high")
    assert live_binding.compare(agent, facts) == {}
    (proc / "42" / "cmdline").write_bytes(b"claude\0--model\0sonnet\0--effort\0low\0")
    facts = live_binding.read(agent, 42, proc)
    assert (facts["model"], facts["effort"]) == ("sonnet", "low")
    assert set(live_binding.compare(agent, facts)) == {"model", "effort"}


def test_flagless_codex_session_reads_model_and_effort_from_its_home(mounted):
    agent, proc, home = mounted
    agent = replace(
        agent,
        harness="codex",
        model="gpt-6.1-sol",
        account="default",
        profile_decision={"validation": {"home": str(home), "model": "gpt-6.1-sol", "effort": "high"}},
    )
    root = proc / "42"
    (root / "comm").write_text("codex")
    (root / "environ").write_bytes(f"CODEX_HOME={home}\0AGENTIHOOKS_PROFILE=engineer\0".encode())
    (root / "cmdline").write_bytes(b"codex\0")
    (home / "config.toml").write_text(
        'model = "gpt-6.1-sol"\nmodel_reasoning_effort = "high"\n\n[features]\nhooks = true\n'
    )
    wrapper = home / "agentihooks-hook.sh"
    wrapper.touch()
    wrapper.chmod(0o700)
    hooks = {event: [{"hooks": [{"type": "command", "command": str(wrapper)}]}] for event in EVENTS}
    (home / "hooks.json").write_text(json.dumps({"hooks": hooks}))
    facts = live_binding.read(agent, 42, proc)
    assert (facts["model"], facts["effort"]) == ("gpt-6.1-sol", "high")
    assert live_binding.compare(agent, facts) == {}
    (root / "cmdline").write_bytes(b'codex\0-m\0gpt-7\0-c\0model_reasoning_effort="low"\0')
    facts = live_binding.read(agent, 42, proc)
    assert (facts["model"], facts["effort"]) == ("gpt-7", "low")
    assert set(live_binding.compare(agent, facts)) == {"model", "effort"}


@pytest.fixture
def hive_codex(mounted):
    agent, proc, home = mounted
    agent = replace(
        agent,
        harness="codex",
        lane="ci",
        model="gpt-6.1-sol",
        account="default",
        profile_decision={"validation": {"home": str(home), "model": "gpt-6.1-sol", "effort": "high"}},
    )
    root = proc / "42"
    (root / "comm").write_text("codex")
    (root / "environ").write_bytes(f"CODEX_HOME={home}\0AGENTIHOOKS_PROFILE=engineer\0".encode())
    (home / "config.toml").write_text("[features]\nhooks = true\n")
    wrapper = home / "agentihooks-hook.sh"
    wrapper.touch()
    wrapper.chmod(0o700)
    hooks = {event: [{"hooks": [{"type": "command", "command": str(wrapper)}]}] for event in EVENTS}
    (home / "hooks.json").write_text(json.dumps({"hooks": hooks}))
    return agent, proc, root


def test_codex_app_server_on_a_hive_reads_its_model_from_the_config_override(hive_codex):
    agent, proc, root = hive_codex
    (root / "cmdline").write_bytes(
        b'codex\0app-server\0--listen\0unix:/run/x.sock\0-c\0model="gpt-6.1-sol"\0-c\0model_reasoning_effort="high"\0'
    )
    facts = live_binding.read(agent, 42, proc)
    assert (facts["model"], facts["effort"]) == ("gpt-6.1-sol", "high")
    assert live_binding.compare(agent, facts) == {}
    (root / "cmdline").write_bytes(b'codex\0app-server\0-c\0model="gpt-7"\0-c\0model_reasoning_effort="high"\0')
    facts = live_binding.read(agent, 42, proc)
    assert live_binding.compare(agent, facts) == {"model": {"expected": "gpt-6.1-sol", "actual": "gpt-7"}}
    home = Path(facts["home"])
    (home / "config.toml").write_text('model = "gpt-5"\n\n[features]\nhooks = true\n')
    assert live_binding.read(agent, 42, proc)["model"] == "gpt-7"
    (root / "cmdline").write_bytes(b'codex\0app-server\0-m\0gpt-6.1-sol\0-c\0model="gpt-7"\0')
    assert live_binding.read(agent, 42, proc)["model"] == "gpt-6.1-sol"
    (root / "cmdline").write_bytes(b"codex\0app-server\0")
    assert live_binding.read(agent, 42, proc)["model"] == "gpt-5"
    (root / "cmdline").write_bytes(b'codex\0-c\0model="gpt-7"\0')
    assert live_binding.read(agent, 42, proc)["model"] == "gpt-7"


def test_codex_hive_agent_with_no_model_reading_is_unknown_not_mismatched(hive_codex, ticking):
    store, _, _ = ticking
    agent, proc, root = hive_codex
    (root / "cmdline").write_bytes(b"codex\0app-server\0--listen\0unix:/run/x.sock\0")
    facts = live_binding.read(agent, 42, proc)
    assert (facts["model"], facts["effort"]) == ("", "")
    store.put_agent("sw", agent)
    assert live_binding.record(store, "sw", agent, facts, 5) == {}
    report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), agent.name))
    assert (report["state"], report["unobserved"]) == ("matching", {"model": "gpt-6.1-sol", "effort": "high"})
    assert [(f.as_dict(), f.measure) for f in live_binding.findings(store, "sw")] == [
        (
            {
                "kind": "live binding",
                "subject": f"{agent.name}/{field}",
                "summary": f"{agent.name} has no observed {field}",
                "evidence": [f"expected {expected}; observed none, so it is unknown and never retires the agent"],
                "threshold": "assigned launch must be observed",
            },
            1,
        )
        for field, expected in (("model", "gpt-6.1-sol"), ("effort", "high"))
    ]


@pytest.mark.parametrize("content", ["broken", "[]"])
def test_unparseable_hook_configuration_is_refused(mounted, content):
    agent, proc, home = mounted
    (home / "settings.json").write_text(content)
    assert live_binding.read(agent, 42, proc)["hooks"] is False


def test_foreign_hooks_do_not_count_as_agentihooks(mounted):
    agent, proc, home = mounted
    hooks = {event: [{"hooks": [{"command": "echo ready"}]}] for event in EVENTS}
    (home / "settings.json").write_text(json.dumps({"hooks": hooks}))
    assert live_binding.read(agent, 42, proc)["hooks"] is False


@pytest.mark.parametrize("command", ["python -m hooks.mcp", "echo python -m hooks", "echo agentihooks-hook.sh"])
def test_non_lifecycle_commands_do_not_count_as_hooks(mounted, command):
    agent, proc, home = mounted
    data = json.loads((home / "settings.json").read_text())
    for groups in data["hooks"].values():
        groups[0]["hooks"][0]["command"] = command
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is False


@pytest.mark.parametrize("command", ["false && python3 -m hooks", "/missing/agentihooks-hook.sh"])
def test_unexecutable_lifecycle_registration_is_refused(mounted, command):
    agent, proc, home = mounted
    data = json.loads((home / "settings.json").read_text())
    for groups in data["hooks"].values():
        groups[0]["hooks"][0]["command"] = command
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is False


def test_prompt_hook_cannot_replace_command_hook(mounted):
    agent, proc, home = mounted
    data = json.loads((home / "settings.json").read_text())
    data["hooks"]["SessionStart"][0]["hooks"][0]["type"] = "prompt"
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is False


@pytest.fixture
def ticking():
    from scripts.swarm.store import RedisStore, SwarmConfig
    from tests.store_double import StoreDouble
    from tests.swarm.test_tick import FakeLedger, FakeRuntime

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    runtime = FakeRuntime()
    runtime.bindings = lambda agents: {a.name: {**live_binding.assignment(a), "hooks": True} for a in agents}
    ledger = FakeLedger([{"id": "one"}])
    return store, runtime, ledger


@pytest.fixture
def launched(ticking: tuple[RedisStore, FakeRuntime, FakeLedger]) -> tuple[RedisStore, FakeRuntime, FakeLedger]:
    """``ticking`` with an agent already launched on task one: seated through hub admission and started at 100 on a
    pane, listed by the runtime and holding its launch row, so no tick spawns it."""
    from scripts.swarm.commands import hive_id
    from tests.helpers import store_seed
    from tests.helpers.seat import seat_agent

    store, runtime, ledger = ticking
    agent = replace(seat_agent(store, ledger, "sw", "one", hive_id(), clock=lambda: 100), launched_at=100)
    store.execution_registry.update("sw", agent)
    runtime.live.add(agent.name)
    store_seed.record_launch(store, "sw", agent, "started")
    return ticking


def relaunched(store: RedisStore, ledger: FakeLedger, at: int) -> dict[str, Any]:
    """Seats the successor hub admission places on task one once the tick reclaimed it, at ``at``, and returns the
    task admission handed its hive, the saved launch assignment included."""
    from scripts.hub import admission
    from scripts.swarm import readiness
    from scripts.swarm.commands import hive_id
    from tests.helpers.seat import seat_agent

    generation = readiness.generation(ledger.rows["one"])
    seat_agent(store, ledger, "sw", "one", hive_id(), clock=lambda: at)
    return json.loads(store.redis.get(store.key("sw", admission.ADMITTED, "one", str(generation))))["task"]


@pytest.mark.parametrize("field", ["home", "profile", "model", "effort", "account", "hooks", "harness"])
def test_tick_reclaims_each_mismatched_agent_on_its_task(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger], field: str
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = replace(next(a for a in store.agents("sw") if a.lane == "eng"), profile="engineer")
    store.put_agent("sw", old)
    runtime.bindings = lambda agents: {
        a.name: {
            **live_binding.assignment(a),
            "hooks": True,
            **({field: False if field == "hooks" else "wrong"} if a.name == old.name else {}),
        }
        for a in agents
    }
    actions = tick("sw", store, ledger, runtime, 200)
    admitted = relaunched(store, ledger, 200)
    new = next(a for a in store.agents("sw") if a.lane == "eng")
    assert new.name != old.name
    assert new.task == old.task
    assert new.seat == old.seat
    assert old.name in runtime.killed
    assert old.pane_id in runtime.closed
    assert admitted["launch_assignment"]["model"] == old.model
    assert admitted["launch_assignment"]["account"] == old.account
    assert any(field in action for action in actions)
    found = live_binding.findings(store, "sw")
    assert not any(f.subject.startswith(f"{old.name}/") for f in found)
    assert ledger.rows["one"]["claimed_by"] == new.name


def test_tick_keeps_an_agent_whose_live_model_reads_blank(launched: tuple[RedisStore, FakeRuntime, FakeLedger]) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    agent = replace(next(a for a in store.agents("sw") if a.lane == "eng"), profile="engineer", model="gpt-6.1-sol")
    store.put_agent("sw", agent)
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": True, "model": ""} for a in agents
    }
    tick("sw", store, ledger, runtime, 200)
    assert agent.name not in runtime.killed
    found = [f.summary for f in live_binding.findings(store, "sw") if f.subject.startswith(f"{agent.name}/")]
    assert found == [f"{agent.name} has no observed model"]


def test_matching_agents_are_checked_on_every_pass(launched: tuple[RedisStore, FakeRuntime, FakeLedger]) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    before = store.agents("sw")
    tick("sw", store, ledger, runtime, 200)
    tick("sw", store, ledger, runtime, 300)
    assert store.agents("sw") == before
    reports = store.redis.hgetall(store.key("sw", "live-bindings"))
    assert set(reports) == {a.name for a in before}
    assert all(json.loads(raw)["at"] == 300 for raw in reports.values())
    assert all(json.loads(raw)["state"] == "matching" for raw in reports.values())
    assert not runtime.killed


def test_failed_retirement_keeps_claim_and_retries(launched: tuple[RedisStore, FakeRuntime, FakeLedger]) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    runtime.stuck.add(old.name)
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": a.name != old.name} for a in agents
    }
    tick("sw", store, ledger, runtime, 200)
    assert any(a.name == old.name and a.state == "retiring" for a in store.agents("sw"))
    assert ledger.rows["one"]["claimed_by"] == old.name
    runtime.stuck.clear()
    tick("sw", store, ledger, runtime, 300)
    assert old not in store.agents("sw")


def test_partial_retirement_failure_retains_ownership_until_pane_closes(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import STARTUP_GRACE_MS, tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": a.name != old.name} for a in agents if a.name in runtime.live
    }
    retire = runtime.retire

    def partial(agent, homes=()):
        if agent.name == old.name:
            runtime.live.discard(old.name)
            return False
        return retire(agent, homes)

    runtime.retire = partial
    tick("sw", store, ledger, runtime, STARTUP_GRACE_MS + 200)
    assert any(a.name == old.name for a in store.agents("sw"))
    assert ledger.rows["one"]["claimed_by"] == old.name
    assert old.pane_id not in runtime.closed
    runtime.retire = retire
    tick("sw", store, ledger, runtime, STARTUP_GRACE_MS + 300)
    assert all(a.name != old.name for a in store.agents("sw"))
    assert old.pane_id in runtime.closed
    assert ledger.rows["one"]["claimed_by"] != old.name


def test_finished_pane_is_closed_without_a_pane_finding(launched: tuple[RedisStore, FakeRuntime, FakeLedger]) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    store.put_agent("sw", replace(old, state="finished"))
    ledger.rows["one"].update(state="done", done=True)
    tick("sw", store, ledger, runtime, 200)
    assert old.pane_id in runtime.closed
    assert old not in store.agents("sw")
    assert live_binding.findings(store, "sw") == []


def test_relaunch_preserves_native_assignment_options(tmp_path, monkeypatch):
    from tests.swarm.test_runtime import _launched

    saved = {"profile": "engineer", "harness": "claude", "model": "sonnet", "effort": "medium", "account": "team"}
    passed = _launched(
        tmp_path, monkeypatch, "eng", {"id": "one", "title": "Verify", "profile": "qa", "launch_assignment": saved}
    )
    assert passed[:2] == ["--route", "team"]
    assert passed[passed.index("--model") + 1] == "sonnet"
    assert passed[passed.index("--effort") + 1] == "medium"


def test_relaunch_with_empty_assignment_options_chooses_afresh(tmp_path, monkeypatch):
    from tests.swarm.test_runtime import _launched

    saved = {"profile": "master", "harness": "", "model": "", "effort": "", "account": "", "seat": "master@sw"}
    passed = _launched(tmp_path, monkeypatch, "master", {"id": "master", "title": "Master", "launch_assignment": saved})
    assert "--route" not in passed


def test_runtime_reads_only_processes_named_in_assignments(mounted, monkeypatch):
    from types import SimpleNamespace

    from scripts import terminate_agent
    from scripts.swarm.runtime import HerdrRuntime

    agent, proc, _ = mounted
    monkeypatch.setattr(
        terminate_agent,
        "sessions",
        lambda: [
            SimpleNamespace(
                name=agent.name,
                target="claude",
                status="alive",
                session_id="",
                process=SimpleNamespace(pid=42, start_time=1),
            ),
            SimpleNamespace(name="foreign", process=SimpleNamespace(pid=99)),
        ],
    )
    calls = []

    def read(record, pid):
        calls.append((record.name, pid))
        return {"hooks": True}

    monkeypatch.setattr(live_binding, "read", read)
    assert HerdrRuntime().bindings([agent]) == {agent.name: {"hooks": True}}
    assert calls == [(agent.name, 42)]


def test_reports_are_visible_in_swarm_health(ticking):
    from scripts.swarm.status import findings

    store, _, ledger = ticking
    agent = AgentRecord("engineer", "eng", "one", profile="engineer", harness="claude")
    store.put_agent("sw", agent)
    live_binding.record(store, "sw", agent, {**live_binding.assignment(agent), "hooks": False}, 10)
    found = findings(store, "sw", store.config("sw"), ledger.tasks("sw"), [])
    assert any(f["id"] == "live-binding/engineer/hooks" for f in found)


@pytest.mark.parametrize("prefix", ["", "bash ", "sh ", "exec "])
def test_valid_registered_wrapper_forms(mounted, prefix):
    agent, proc, home = mounted
    wrapper = home / "agentihooks-hook.sh"
    wrapper.touch()
    wrapper.chmod(0o700)
    data = json.loads((home / "settings.json").read_text())
    for groups in data["hooks"].values():
        groups[0]["hooks"][0]["command"] = f"{prefix}{wrapper}"
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is True


@pytest.mark.parametrize("prefix, valid", [("", False), ("exec ", False), ("bash ", True), ("sh ", True)])
def test_wrapper_execute_permission_matches_invocation(mounted, prefix, valid):
    agent, proc, home = mounted
    wrapper = home / "agentihooks-hook.sh"
    wrapper.touch()
    wrapper.chmod(0o600)
    data = json.loads((home / "settings.json").read_text())
    data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = f"{prefix}{wrapper}"
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is valid


@pytest.mark.parametrize("prefix", ["", "exec ", "cd {home} && "])
def test_valid_python_lifecycle_forms(mounted, prefix):
    agent, proc, home = mounted
    data = json.loads((home / "settings.json").read_text())
    for groups in data["hooks"].values():
        groups[0]["hooks"][0]["command"] = prefix.replace("{home}", str(home)) + "python3 -m hooks"
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is True


@pytest.mark.parametrize(
    "command",
    [
        "",
        "bash",
        "sh",
        "exec",
        "cd",
        "cd /missing && python3 -m hooks",
        "cd / python3 -m hooks",
        "python3 -m",
        "python3 -m other",
        "python3.12 -m hooks.mcp",
    ],
)
def test_invalid_registered_command_forms(mounted, command):
    agent, proc, home = mounted
    data = json.loads((home / "settings.json").read_text())
    data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = command
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is False


def test_disable_all_hooks_overrides_valid_registration(mounted):
    agent, proc, home = mounted
    data = json.loads((home / "settings.json").read_text())
    data["disableAllHooks"] = True
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is False


def test_absent_live_environment_fields_are_named(mounted):
    agent, proc, _ = mounted
    (proc / "42" / "environ").write_bytes(b"AH_CC_TOKEN_team=private-value\0")
    facts = live_binding.read(agent, 42, proc)
    assert facts["home"] == ""
    assert facts["profile"] == ""
    assert facts["hooks"] is False
    assert live_binding.compare(agent, facts)["home"]["actual"] == ""


def test_invalid_utf8_in_unrelated_process_argument_does_not_hide_launch_facts(mounted):
    agent, proc, _ = mounted
    with (proc / "42" / "cmdline").open("ab") as stream:
        stream.write(b"--unused=\xff\0")
    assert live_binding.compare(agent, live_binding.read(agent, 42, proc)) == {}


def test_legacy_assignment_uses_the_profile_home_and_saved_fields(tmp_path, monkeypatch):
    from pathlib import Path

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    agent = AgentRecord(
        "old", "eng", "one", harness="codex", profile="engineer", model="gpt-6.1-sol", effort="high", account="default"
    )
    assert live_binding.assignment(agent) == {
        "home": str(tmp_path / ".agentihooks" / "profiles" / "engineer" / "codex"),
        "harness": "codex",
        "profile": "engineer",
        "model": "gpt-6.1-sol",
        "effort": "high",
        "account": "default",
    }


def test_mismatch_report_and_health_evidence_are_complete(ticking):
    store, _, _ = ticking
    agent = AgentRecord("engineer", "eng", "one", harness="claude", profile="engineer")
    store.put_agent("sw", agent)
    differences = live_binding.record(store, "sw", agent, {"pane": "open"}, 123)
    assert differences == {"pane": {"expected": "closed", "actual": "open"}}
    assert json.loads(store.redis.hget(store.key("sw", "live-bindings"), "engineer")) == {
        "agent": "engineer",
        "at": 123,
        "state": "mismatched",
        "differences": differences,
    }
    found = live_binding.findings(store, "sw")
    assert len(found) == 1
    assert found[0].as_dict() == {
        "kind": "live binding",
        "subject": "engineer/pane",
        "summary": "engineer differs in pane",
        "evidence": ["expected closed; observed open"],
        "threshold": "assigned launch must match",
    }
    assert found[0].measure == 1


@pytest.mark.feature("live-binding-process-provenance")
@pytest.mark.parametrize(
    ("hive", "owned"), [("hive-a", "owned by pane on hive-a"), ("", "owned by pane on no recorded host")]
)
def test_a_pane_process_absence_names_this_observer_and_the_agents_hive(
    ticking: tuple, monkeypatch: pytest.MonkeyPatch, hive: str, owned: str
) -> None:
    store, _, _ = ticking
    monkeypatch.setattr("socket.gethostname", lambda: "controller")
    seated = AgentRecord(
        store.next_name("sw", "eng"), "eng", "one", seat="eng-1@sw", harness="claude", profile="engineer", hive=hive
    )
    agent = store.start_execution("sw", seated)
    process = {
        "expected": True,
        "actual": False,
        "observer": "controller",
        "owner": {"transport": "pane", "host": hive},
    }

    assert live_binding.record(store, "sw", agent, {"process": False}, 123) == {"process": process}
    assert json.loads(store.redis.hget(store.key("sw", "live-bindings"), agent.name)) == {
        "agent": agent.name,
        "at": 123,
        "state": "mismatched",
        "differences": {"process": process},
    }
    assert [finding.as_dict()["evidence"] for finding in live_binding.findings(store, "sw")] == [
        ["expected True; observed False", "observed by controller", owned]
    ]


@pytest.mark.feature("live-binding-process-provenance")
def test_a_process_mismatch_stored_before_provenance_still_renders_its_flag(ticking: tuple) -> None:
    store, _, _ = ticking
    store.put_agent("sw", AgentRecord("engineer", "eng", "one", harness="claude", profile="engineer"))
    old = {"expected": True, "actual": False}
    report = {"agent": "engineer", "at": 123, "state": "mismatched", "differences": {"process": old}}
    store.redis.hset(store.key("sw", "live-bindings"), "engineer", json.dumps(report))

    assert [finding.as_dict()["evidence"] for finding in live_binding.findings(store, "sw")] == [
        ["expected True; observed False"]
    ]


@pytest.mark.feature("live-binding-process-provenance")
def test_only_a_fact_with_the_process_absent_names_its_observer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("socket.gethostname", lambda: "hive-host")
    facts = {"absent": {"process": False}, "live": {"process": True}, "unread": {}}

    assert live_binding.observed(facts) == {
        "absent": {"process": False, "observer": "hive-host"},
        "live": {"process": True},
        "unread": {},
    }


def test_departed_agents_raise_no_finding_while_a_seated_mismatch_does(ticking):
    store, _, _ = ticking
    seated = AgentRecord("seated", "eng", "one", harness="claude", profile="engineer", started_at=2)
    superseded = AgentRecord("superseded", "eng", "one", harness="claude", profile="engineer", started_at=1)
    finished = AgentRecord("finished", "eng", "two", harness="claude", profile="engineer", state="finished")
    dropped = AgentRecord("dropped", "eng", "three", harness="claude", profile="engineer")
    older = AgentRecord("older", "eng", "four", harness="claude", profile="engineer", started_at=1)
    ended = AgentRecord("ended", "eng", "four", harness="claude", profile="engineer", started_at=2, state="finished")
    for agent in (seated, superseded, finished, older, ended):
        store.put_agent("sw", agent)
    for agent in (superseded, seated, finished, dropped, older, ended):
        live_binding.record(store, "sw", agent, {"process": False}, 10)
    assert [f.subject for f in live_binding.findings(store, "sw")] == ["seated/process"]


def test_relaunch_never_reclassifies_the_assigned_profile(tmp_path, monkeypatch):
    from scripts.swarm import profile_choice
    from tests.swarm.test_runtime import _launched

    def refuse(*args):
        pytest.fail("the saved assignment must not be classified")

    monkeypatch.setattr(profile_choice, "choose", refuse)
    saved = {"profile": "engineer", "harness": "claude", "model": "opus", "effort": "high", "account": "team"}
    _launched(
        tmp_path, monkeypatch, "eng", {"id": "one", "title": "Verify", "profile": "qa", "launch_assignment": saved}
    )


@pytest.mark.parametrize("fields", [{"state": "done"}, {"state": "blocked"}, {"state": "handoff"}, {"done": True}])
def test_ended_task_closes_its_pane_on_the_same_tick_without_a_pane_finding(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger], fields: dict[str, Any]
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    ledger.rows["one"].update(fields)
    tick("sw", store, ledger, runtime, 200)
    assert old.pane_id in runtime.closed
    assert store.redis.hget(store.key("sw", "live-bindings"), old.name) is None
    assert live_binding.findings(store, "sw") == []
    assert not any(task.get("launch_assignment") for task in runtime.tasks)


def test_finished_agent_on_open_task_closes_its_pane_without_a_pane_finding(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    store.put_agent("sw", replace(old, state="finished"))
    tick("sw", store, ledger, runtime, 200)
    assert old.pane_id in runtime.closed
    assert store.redis.hget(store.key("sw", "live-bindings"), old.name) is None


def test_pending_relaunch_assignment_is_cleared_after_worker_launch(
    ticking: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.hub import admission
    from scripts.swarm.commands import hive_id
    from tests.helpers.seat import seat_agent

    store, runtime, ledger = ticking
    saved = {
        "profile": "engineer",
        "harness": "claude",
        "model": "opus",
        "effort": "high",
        "account": "team",
        "seat": "eng-2@sw",
    }
    store.redis.hset(store.key("sw", "launch-assignments"), "one", json.dumps(saved))
    seat_agent(store, ledger, "sw", "one", hive_id(), clock=lambda: 100)
    admitted = json.loads(store.redis.get(store.key("sw", admission.ADMITTED, "one", "0")))["task"]
    assert next(a for a in store.agents("sw") if a.lane == "eng").seat == "eng-2@sw"
    assert admitted["launch_assignment"] == saved
    assert store.redis.hget(store.key("sw", "launch-assignments"), "one") is None


def test_pending_master_relaunch_assignment_is_cleared_after_launch(ticking: Any) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = ticking
    saved = {"profile": "master", "harness": "claude", "model": "opus", "effort": "high", "account": "team"}
    store.redis.hset(store.key("sw", "launch-assignments"), "master", json.dumps(saved))
    tick("sw", store, ledger, runtime, 100)
    assert runtime.masters[-1][1]["launch_assignment"] == {**saved, "effort": "xhigh"}
    assert store.redis.hget(store.key("sw", "launch-assignments"), "master") is None


def test_awaiting_decision_agent_is_skipped_without_skipping_its_peer(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    store.put_agent("sw", replace(old, state="awaiting-decision"))
    runtime.bindings = lambda agents: {a.name: {"process": False} for a in agents}
    tick("sw", store, ledger, runtime, 200)
    assert any(a.name == old.name for a in store.agents("sw"))
    assert old.name not in runtime.killed
    assert any(name.startswith("master") for name in runtime.killed)


def test_one_finished_or_missing_process_does_not_skip_later_agents(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    ledger.rows["one"].update(state="done", done=True)
    actions = tick("sw", store, ledger, runtime, 200)
    assert old.pane_id in runtime.closed
    master = next(a for a in store.agents("sw") if a.lane == "master")
    assert json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))["at"] == 200
    assert all(action is not None for action in actions)


def test_closed_finished_pane_does_not_create_an_open_pane_finding(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    ledger.rows["one"].update(state="done", done=True)
    runtime.closed.append(old.pane_id)
    tick("sw", store, ledger, runtime, 200)
    assert not any(f.subject == f"{old.name}/pane" for f in live_binding.findings(store, "sw"))


def test_multiple_mismatches_are_reported_in_order(launched: tuple[RedisStore, FakeRuntime, FakeLedger]) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    runtime.stuck.add(old.name)
    runtime.bindings = lambda agents: {
        a.name: {
            **live_binding.assignment(a),
            "hooks": True,
            **({"model": "wrong", "effort": "wrong"} if a.name == old.name else {}),
        }
        for a in agents
    }
    actions = tick("sw", store, ledger, runtime, 200)
    assert actions == [f"could not retire {old.name} after mismatched model, effort, retrying next tick"]


def test_recovered_registration_restores_working_state(launched: tuple[RedisStore, FakeRuntime, FakeLedger]) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    store.put_agent("sw", replace(old, state="retiring"))
    tick("sw", store, ledger, runtime, 200)
    assert next(a for a in store.agents("sw") if a.name == old.name).state == "working"
    assert not runtime.killed


def test_missing_process_retry_has_named_evidence_and_checks_other_agents(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    store.put_agent("sw", replace(old, state="retiring"))
    runtime.stuck.add(old.name)
    runtime.live.remove(old.name)
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": True} for a in agents if a.name in runtime.live
    }
    tick("sw", store, ledger, runtime, 200)
    report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), old.name))
    assert report["differences"] == {"process": _absent(old.hive)}
    master = next(a for a in store.agents("sw") if a.lane == "master")
    assert json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))["at"] == 200
    assert master.name in runtime.named


def test_missing_unbound_agent_does_not_skip_the_live_master(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    runtime.live.remove(old.name)
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": True} for a in agents if a.name in runtime.live
    }
    tick("sw", store, ledger, runtime, 200)
    master = next(a for a in store.agents("sw") if a.lane == "master")
    assert json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))["at"] == 200


def test_python_lifecycle_accepts_hook_module_arguments(mounted):
    agent, proc, home = mounted
    data = json.loads((home / "settings.json").read_text())
    data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = "python3 -m hooks argument"
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is True


def test_cd_preamble_can_invoke_the_registered_wrapper(mounted):
    agent, proc, home = mounted
    wrapper = home / "agentihooks-hook.sh"
    wrapper.touch()
    wrapper.chmod(0o700)
    data = json.loads((home / "settings.json").read_text())
    data["hooks"]["SessionStart"][0]["hooks"][0]["command"] = f"cd {home} && {wrapper}"
    (home / "settings.json").write_text(json.dumps(data))
    assert live_binding.read(agent, 42, proc)["hooks"] is True


@pytest.mark.parametrize(
    "validated_pid, conversation, expected",
    [
        (22, "", 22),
        (99, "", None),
        (None, "current", 22),
        (None, "", 11),
    ],
)
def test_named_proof_process_cannot_shadow_assigned_session(monkeypatch, validated_pid, conversation, expected):
    from types import SimpleNamespace

    from scripts import terminate_agent
    from scripts.swarm.runtime import HerdrRuntime

    def item(pid, target, status, session_id, started):
        return SimpleNamespace(
            name="engineer",
            target=target,
            status=status,
            session_id=session_id,
            process=SimpleNamespace(pid=pid, start_time=started),
        )

    items = [
        item(33, "codex", "unregistered", "proof", 1),
        item(22, "claude", "alive", "current", 3),
        item(11, "claude", "alive", "original", 2),
    ]
    monkeypatch.setattr(terminate_agent, "sessions", lambda: items)
    validation = {"pid": validated_pid} if validated_pid is not None else {}
    agent = AgentRecord(
        "engineer",
        "eng",
        "one",
        harness="claude",
        conversation_id=conversation,
        profile_decision={"validation": validation},
    )
    monkeypatch.setattr(live_binding, "read", lambda agent, pid: {"pid": pid})
    runtime = HerdrRuntime()
    assert runtime.bindings([agent]) == {"engineer": {"pid": expected} if expected else {"process": False}}


def test_retirement_uses_the_same_process_the_verifier_checked(monkeypatch):
    from types import SimpleNamespace

    from scripts import terminate_agent
    from scripts.swarm.runtime import HerdrRuntime

    monkeypatch.setattr(
        terminate_agent,
        "sessions",
        lambda: [
            SimpleNamespace(
                name="engineer",
                target="claude",
                status="alive",
                session_id="",
                process=SimpleNamespace(pid=11, start_time=1),
            ),
            SimpleNamespace(
                name="engineer",
                target="codex",
                status="unregistered",
                session_id="",
                process=SimpleNamespace(pid=22, start_time=2),
            ),
        ],
    )
    monkeypatch.setattr(live_binding, "read", lambda agent, pid: {"hooks": False})
    from scripts.swarm.reaper import Outcome

    ended = []
    agent = AgentRecord("engineer", "eng", "one", harness="claude")
    runtime = HerdrRuntime(run=lambda argv, **kwargs: pytest.fail("retire never runs terminate-agent"))
    runtime.end = lambda name, pid, homes, start=0: ended.append((name, pid, homes)) or Outcome((pid,))
    runtime.bindings([agent])
    assert runtime.retire(agent) is True
    assert ended == [("engineer", "11", [])]


def test_missing_validated_process_closes_without_terminating_foreign_session(monkeypatch):
    from scripts import terminate_agent
    from scripts.swarm.runtime import HerdrRuntime

    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])

    def refuse(*args, **kwargs):
        pytest.fail("a missing assigned process must not select another process")

    runtime = HerdrRuntime(run=refuse)
    agent = AgentRecord("engineer", "eng", "one", profile_decision={"validation": {"pid": 99}})
    assert runtime.bindings([agent]) == {"engineer": {"process": False}}
    assert runtime.retire(agent) is True


def test_unbound_absent_process_has_no_live_report(monkeypatch):
    from scripts import terminate_agent
    from scripts.swarm.runtime import HerdrRuntime

    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    assert HerdrRuntime().bindings([AgentRecord("engineer", "eng", "one")]) == {}


@pytest.mark.feature("hive-listed-agent-no-local-process-fact")
@pytest.mark.parametrize(
    ("hive", "names", "expected"),
    [
        ("hive-a", ["engineer@zz"], {}),
        ("hive-a", ["other@zz"], {"engineer@zz": {"process": False}}),
        ("hive-a", [], {"engineer@zz": {"process": False}}),
        ("controller", ["engineer@zz"], {"engineer@zz": {"process": False}}),
    ],
)
def test_a_validated_agent_a_live_hive_lists_has_no_process_fact_on_a_host_without_its_session(
    ticking: tuple, monkeypatch: pytest.MonkeyPatch, hive: str, names: list[str], expected: dict
) -> None:
    from scripts import terminate_agent
    from scripts.hive import reports
    from scripts.swarm import commands
    from scripts.swarm.runtime import HerdrRuntime

    store, _, _ = ticking
    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    monkeypatch.setattr(reports.registry.hive_state, "index", lambda client: [hive])
    store.redis.set(reports.key(hive), json.dumps({"names": names, "executions": {}, "panes": {}}))
    controller = HerdrRuntime()
    monkeypatch.setattr(controller, "hive", reports.Reports(store.redis))
    agent = AgentRecord("engineer@zz", "eng", "one", hive="hive-a", profile_decision={"validation": {"pid": 99}})
    assert controller.bindings([agent]) == expected
    assert controller._binding_pids == {"engineer@zz": None}


@pytest.mark.feature("hive-listed-agent-no-local-process-fact")
def test_tick_keeps_an_idle_hive_agent_a_live_hive_report_lists_past_its_heartbeat_window(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import terminate_agent
    from scripts.hive import reports
    from scripts.swarm import commands, idle
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    seated = next(a for a in store.agents("sw") if a.lane == "eng")
    validation = {**seated.profile_decision.get("validation", {}), "pid": 99}
    agent = replace(
        seated, hive="hive-a", runtime_target={}, profile_decision={**seated.profile_decision, "validation": validation}
    )
    store.put_agent("sw", agent)
    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [])
    monkeypatch.setattr(reports.registry.hive_state, "index", lambda client: ["hive-a"])
    store.redis.set(reports.key("hive-a"), json.dumps({"names": [agent.name], "executions": {}, "panes": {}}))
    now = 10_000_000
    idle.beat(store.redis, "sw", agent.name, idle.IDLE, now - reports.LOST_MS - 1)
    controller = HerdrRuntime()
    monkeypatch.setattr(controller, "hive", reports.Reports(store.redis))
    monkeypatch.setattr(runtime, "bindings", controller.bindings)
    tick("sw", store, ledger, runtime, now)
    report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), agent.name))
    assert agent.name not in runtime.killed
    assert ledger.rows["one"]["claimed_by"] == agent.name
    assert [(a.name, a.state) for a in store.agents("sw") if a.lane == "eng"] == [(agent.name, agent.state)]
    assert (report["at"], report["state"]) == (100, "matching")


@pytest.mark.parametrize(
    "status, session_id, expected",
    [
        ("alive", "current", {"pid": 22, "rebound": 22}),
        ("unregistered", "current", {"process": False}),
        ("alive", "other", {"process": False}),
    ],
)
def test_a_session_resumed_under_a_new_process_rebinds_by_name_and_conversation(
    monkeypatch, status, session_id, expected
):
    from types import SimpleNamespace

    from scripts import terminate_agent
    from scripts.swarm.runtime import HerdrRuntime

    resumed = SimpleNamespace(
        name="engineer",
        target="claude",
        status=status,
        session_id=session_id,
        process=SimpleNamespace(pid=22, start_time=3),
    )
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [resumed])
    monkeypatch.setattr(live_binding, "read", lambda agent, pid: {"pid": pid})
    agent = AgentRecord(
        "engineer",
        "eng",
        "one",
        harness="claude",
        conversation_id="current",
        profile_decision={"validation": {"pid": 99}},
    )
    assert HerdrRuntime().bindings([agent]) == {"engineer": expected}


@pytest.mark.parametrize(
    "validation, read, expected",
    [
        ({"pid": 22}, {"pid": 22}, {"pid": 22}),
        ({}, {"pid": 22}, {"pid": 22}),
        ({"pid": 99}, {"process": False}, {"process": False}),
    ],
)
def test_bindings_report_a_rebound_only_for_a_live_process_other_than_the_validated_one(
    monkeypatch, validation, read, expected
):
    from types import SimpleNamespace

    from scripts import terminate_agent
    from scripts.swarm.runtime import HerdrRuntime

    session = SimpleNamespace(
        name="engineer",
        target="claude",
        status="alive",
        session_id="current",
        process=SimpleNamespace(pid=22, start_time=3),
    )
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [session])
    monkeypatch.setattr(live_binding, "read", lambda agent, pid: dict(read))
    agent = AgentRecord(
        "engineer",
        "eng",
        "one",
        harness="claude",
        conversation_id="current",
        profile_decision={"validation": validation},
    )
    assert HerdrRuntime().bindings([agent]) == {"engineer": expected}


@pytest.mark.parametrize("panes", [{}, {"w1:p9": "conv", "w1:p8": "conv"}, {"w1:p9": "other"}])
def test_tick_holds_a_resumed_agent_until_one_pane_holds_its_conversation(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger], panes: dict[str, str]
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    old = replace(old, conversation_id="conv", profile_decision={"validation": {"pid": 99}})
    twin = replace(old, name=f"{old.name}-twin", execution_id="", generation=0, hive="")
    store.put_agent("sw", old)
    store.put_agent("sw", twin)
    runtime.conversation_ids = panes
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": True, **({"rebound": 1234} if a.lane == "eng" else {})}
        for a in agents
    }
    actions = tick("sw", store, ledger, runtime, 200)
    now = next(a for a in store.agents("sw") if a.name == old.name)
    assert now.profile_decision["validation"]["pid"] == 99
    assert now.pane_id == old.pane_id
    assert not runtime.killed
    assert {f"held {a.name} until one pane holds its resumed process 1234" for a in (old, twin)} <= set(actions)


@pytest.mark.parametrize(
    "decision, expected",
    [
        ({"profile": "engineer"}, {"profile": "engineer", "validation": {"pid": 7}}),
        ({"validation": {"pid": 1, "canary": "c"}}, {"validation": {"pid": 7, "canary": "c"}}),
    ],
)
def test_rebind_keeps_the_launch_decision_and_moves_only_the_validated_process(ticking, decision, expected):
    from scripts.swarm.tick import _rebind

    store, runtime, _ = ticking
    runtime.conversation_ids = {"w1:p9": "conv", "w1:p8": "other"}
    agent = AgentRecord("engineer", "eng", "one", conversation_id="conv", profile_decision=decision)
    rebound = _rebind("sw", store, runtime, agent, 7)
    assert (rebound.pane_id, rebound.profile_decision) == ("w1:p9", expected)


def test_a_validated_agent_rebinds_to_its_earliest_resumed_session():
    from types import SimpleNamespace

    def session(pid, start):
        return SimpleNamespace(
            name="engineer",
            target="claude",
            status="alive",
            session_id="conv",
            process=SimpleNamespace(pid=pid, start_time=start),
        )

    agent = AgentRecord("engineer", "eng", "one", conversation_id="conv", profile_decision={"validation": {"pid": 99}})
    assert live_binding.bound_session(agent, [session(31, 9), session(32, 4), session(33, 6)]).process.pid == 32


def test_tick_keeps_a_resumed_agent_and_records_its_new_process_and_pane(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    old = replace(
        old, conversation_id="conv", profile_decision={"profile": "engineer", "validation": {"pid": 99, "canary": "c"}}
    )
    store.put_agent("sw", old)
    runtime.conversation_ids = {"w1:p9": "conv", "w1:p8": "other"}
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": True, **({"rebound": 1234} if a.name == old.name else {})}
        for a in agents
    }
    actions = tick("sw", store, ledger, runtime, 200)
    now = next(a for a in store.agents("sw") if a.name == old.name)
    assert now.profile_decision == {"profile": "engineer", "validation": {"pid": 1234, "canary": "c"}}
    assert now.pane_id == "w1:p9"
    assert not runtime.killed
    assert ledger.rows["one"]["claimed_by"] == old.name
    assert f"rebound {old.name} to its resumed process 1234 in pane w1:p9" in actions


@pytest.mark.parametrize("proof_harness, proof_status", [("claude", "unregistered"), ("codex", "alive")])
def test_legacy_reader_prefers_registered_assigned_harness(monkeypatch, proof_harness, proof_status):
    from types import SimpleNamespace

    from scripts import terminate_agent
    from scripts.swarm.runtime import HerdrRuntime

    monkeypatch.setattr(
        terminate_agent,
        "sessions",
        lambda: [
            SimpleNamespace(
                name="engineer",
                target=proof_harness,
                status=proof_status,
                session_id="",
                process=SimpleNamespace(pid=11, start_time=1),
            ),
            SimpleNamespace(
                name="engineer",
                target="claude",
                status="alive",
                session_id="",
                process=SimpleNamespace(pid=22, start_time=2),
            ),
        ],
    )
    monkeypatch.setattr(live_binding, "read", lambda agent, pid: {"pid": pid})
    agent = AgentRecord("engineer", "eng", "one", harness="claude")
    assert HerdrRuntime().bindings([agent]) == {"engineer": {"pid": 22}}


@pytest.mark.parametrize(
    "lanes, expected",
    [({"master": {"profile": "master"}}, "master"), ({}, "master"), ({"master": {"profile": "qa"}}, "qa")],
)
def test_legacy_master_relaunch_uses_its_declared_profile(
    ticking: Any, monkeypatch: pytest.MonkeyPatch, lanes: dict[str, dict[str, str]], expected: str
) -> None:
    from scripts.swarm.tick import tick

    monkeypatch.setenv("AGENTIHOOKS_MASTER_RETIRE_HANDOFF_MINUTES", "0")
    store, runtime, ledger = ticking
    store.update("sw", lanes=lanes)
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "master")
    store.put_agent("sw", replace(old, model="opus", effort="high"))
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": a.name != old.name, "profile": "master"} for a in agents
    }
    tick("sw", store, ledger, runtime, 200)
    saved = runtime.masters[-1][1]["launch_assignment"]
    assert saved["profile"] == expected
    assert saved["model"] == "opus"
    assert saved["effort"] == "xhigh"


def test_legacy_worker_relaunch_prefers_explicit_task_profile(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger],
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    ledger.rows["one"]["profile"] = "qa"
    store.update("sw", lanes={"eng": {"profile": "engineer"}})
    tick("sw", store, ledger, runtime, 100)
    old = replace(next(a for a in store.agents("sw") if a.lane == "eng"), profile="")
    store.put_agent("sw", old)
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": a.name != old.name} for a in agents
    }
    tick("sw", store, ledger, runtime, 200)
    assert relaunched(store, ledger, 200)["launch_assignment"]["profile"] == "qa"


def test_adopted_master_with_an_empty_record_takes_its_live_binding(ticking):
    from pathlib import Path

    from scripts.swarm.tick import tick

    store, runtime, ledger = ticking
    tick("sw", store, ledger, runtime, 100)
    master = next(a for a in store.agents("sw") if a.lane == "master")
    store.put_agent("sw", replace(master, harness="", profile="", model="", effort="", account=""))
    live = {
        "harness": "claude",
        "home": str((Path.home() / ".agentihooks" / "profiles" / "master" / "claude").resolve()),
        "profile": "master",
        "model": "opus",
        "effort": "high",
        "account": "team",
        "hooks": True,
    }
    runtime.bindings = lambda agents: {
        a.name: live if a.name == master.name else {**live_binding.assignment(a), "hooks": True} for a in agents
    }
    tick("sw", store, ledger, runtime, 200)
    kept = next(a for a in store.agents("sw") if a.name == master.name)
    assert master.name not in runtime.killed
    assert (kept.harness, kept.profile, kept.model, kept.effort, kept.account) == (
        "claude",
        "master",
        "opus",
        "high",
        "team",
    )
    assert json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))["state"] == "matching"


def test_master_without_a_complete_relaunch_assignment_is_kept(ticking):
    from scripts.swarm.tick import tick

    store, runtime, ledger = ticking
    tick("sw", store, ledger, runtime, 100)
    master = next(a for a in store.agents("sw") if a.lane == "master")
    store.put_agent("sw", replace(master, harness="", profile="", model="", effort="", account=""))
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": a.name != master.name} for a in agents
    }
    actions = tick("sw", store, ledger, runtime, 200)
    assert master.name not in runtime.killed
    assert any(a.name == master.name for a in store.agents("sw"))
    assert f"kept {master.name} after mismatched hooks: its relaunch assignment is incomplete" in actions
    assert store.redis.hget(store.key("sw", "launch-assignments"), "master") is None


def test_fill_takes_only_the_fields_the_record_lacks():
    agent = AgentRecord("master", "master", "master", account="team")
    filled = live_binding.fill(agent, {"harness": "claude", "profile": "master", "account": "other"})
    assert (filled.harness, filled.profile, filled.model, filled.account) == ("claude", "master", "", "team")
    bound = replace(agent, harness="codex")
    assert live_binding.fill(bound, {"harness": "claude", "model": "opus"}) is bound


def test_retiring_unbound_master_without_a_live_process_is_checked(ticking):
    from scripts.swarm.tick import tick

    store, runtime, ledger = ticking
    tick("sw", store, ledger, runtime, 100)
    master = next(a for a in store.agents("sw") if a.lane == "master")
    store.put_agent("sw", replace(master, harness="", state="retiring"))
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": True} for a in agents if a.name != master.name
    }
    tick("sw", store, ledger, runtime, 200)
    report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), master.name))
    assert report["differences"] == {"process": _absent(master.hive)}


@pytest.mark.parametrize(("age", "kept"), [(0, True), (600_000, True), (600_001, False)])
def test_a_master_another_hive_reports_with_a_fresh_heartbeat_stays_live_when_its_pane_lookup_fails(
    ticking: tuple, monkeypatch: pytest.MonkeyPatch, age: int, kept: bool
) -> None:
    from scripts.hive import reports
    from scripts.swarm import commands, idle
    from scripts.swarm.tick import tick

    store, runtime, ledger = ticking
    monkeypatch.setenv("AGENTIHOOKS_MASTER_FALLBACK_MINUTES", "10")
    tick("sw", store, ledger, runtime, 100)
    master = next(a for a in store.agents("sw") if a.lane == "master")
    store.put_agent("sw", replace(master, state="retiring", hive="", runtime_target={}))
    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    monkeypatch.setattr(reports.registry.hive_state, "index", lambda client: ["root"])
    store.redis.set(reports.key("root"), json.dumps({"names": [master.name], "executions": {}, "panes": {}}))
    now = 10_000_000
    idle.beat(store.redis, "sw", master.name, idle.WORKING, now - age)
    runtime.bindings = lambda agents: {
        a.name: {"process": False} if a.name == master.name else {**live_binding.assignment(a), "hooks": True}
        for a in agents
    }
    tick("sw", store, ledger, runtime, now)
    report = store.redis.hget(store.key("sw", "live-bindings"), master.name)
    if kept:
        masters = [a for a in store.agents("sw") if a.lane == "master"]
        assert [(a.name, a.state) for a in masters] == [(master.name, "working")]
        assert master.name not in runtime.killed
        assert report is None
    else:
        assert json.loads(report)["differences"] == {"process": _absent("")}


@pytest.mark.parametrize(
    ("lane", "target", "holders", "kept"),
    [
        ("master", {}, {"root"}, True),
        ("master", {}, {"root", "controller"}, True),
        ("master", {}, {"controller"}, False),
        ("master", {}, set(), False),
        ("master", {"host_id": "stable"}, {"stable"}, False),
        ("master", {"host_id": "controller"}, {"root"}, False),
        ("eng", {}, {"root"}, False),
    ],
)
def test_only_an_untargeted_master_another_hive_lists_is_kept_unjudged(
    ticking: tuple, monkeypatch: pytest.MonkeyPatch, lane: str, target: dict, holders: set, kept: bool
) -> None:
    from scripts.swarm import commands, held_elsewhere, idle

    store, _, _ = ticking
    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    agent = AgentRecord("held@zz", lane, "two", state="working", runtime_target=target)
    idle.beat(store.redis, "sw", agent.name, idle.WORKING, 100)
    listed = {agent.name: holders} if holders else {}
    assert held_elsewhere.keep("sw", store, agent, listed, 100) is kept
    assert agent.name not in {a.name for a in store.agents("sw")}


def test_holders_maps_each_listed_name_to_every_hive_and_skips_a_report_without_names(
    ticking: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import reports
    from scripts.swarm import held_elsewhere

    store, _, _ = ticking
    monkeypatch.setattr(reports.registry.hive_state, "index", lambda client: ["root", "stable", "bare"])
    store.redis.set(reports.key("root"), json.dumps({"names": ["master@a", "eng@b"]}))
    store.redis.set(reports.key("stable"), json.dumps({"names": ["eng@b"]}))
    store.redis.set(reports.key("bare"), json.dumps({"executions": {}}))
    assert held_elsewhere.holders(store) == {"master@a": {"root"}, "eng@b": {"root", "stable"}}


def test_a_kept_master_does_not_skip_later_agents(ticking):
    from scripts.swarm.tick import tick

    store, runtime, ledger = ticking
    tick("sw", store, ledger, runtime, 100)
    master = next(a for a in store.agents("sw") if a.lane == "master")
    store.put_agent("sw", replace(master, harness="", profile="", model="", effort="", account=""))
    later = AgentRecord("worker@zz", "eng", "two", harness="claude", profile="engineer", model="opus", effort="high")
    store.put_agent("sw", later)
    runtime.bindings = lambda agents: {
        a.name: {**live_binding.assignment(a), "hooks": a.name != master.name} for a in agents
    }
    tick("sw", store, ledger, runtime, 200)
    assert json.loads(store.redis.hget(store.key("sw", "live-bindings"), later.name))["at"] == 200


HIVE_HOME = "/home/worker/.agentihooks/profiles/.homes/engineer/abc/claude"


def _hosted(
    store: RedisStore, agent: AgentRecord, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, report: bool = True
) -> AgentRecord:
    from scripts.hive import join_report
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    hosted = store.start_execution(
        "sw",
        replace(
            agent,
            profile="engineer",
            harness="claude",
            hive="stable",
            runtime_target={"host_id": "stable"},
            profile_decision={},
            execution_id="",
            generation=0,
        ),
        agent.execution_id,
    )
    if report:
        checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
        context = {"home": HIVE_HOME, "profile": "engineer", "harness": "claude"}
        join_report.start(store.redis, "sw", hosted, "session", checks, context, 150)
    return hosted


def _hive_facts(agent: AgentRecord) -> dict:
    return {**live_binding.assignment(agent), "home": HIVE_HOME, "hooks": True}


def test_hosted_agent_takes_the_home_its_hive_join_report_names(
    launched: tuple, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    hosted = _hosted(store, old, monkeypatch, tmp_path)
    assert live_binding.assignment(hosted)["home"] == str(
        tmp_path / ".agentihooks" / "profiles" / "engineer" / "claude"
    )
    filled = live_binding.hosted_home(store, hosted)
    assert filled.profile_decision == {"validation": {"home": HIVE_HOME}}
    assert live_binding.assignment(filled)["home"] == HIVE_HOME
    assert live_binding.hosted_home(store, filled) == filled
    runtime.bindings = lambda agents: {a.name: _hive_facts(a) for a in agents}
    tick("sw", store, ledger, runtime, 200)
    assert hosted.name not in runtime.killed
    kept = next(a for a in store.agents("sw") if a.name == hosted.name)
    assert kept.profile_decision["validation"]["home"] == HIVE_HOME
    report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), hosted.name))
    assert (report["state"], report["differences"]) == ("matching", {})


def test_hosted_home_keeps_a_validated_home_and_other_validation_fields(
    launched: tuple, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    hosted = _hosted(store, next(a for a in store.agents("sw") if a.lane == "eng"), monkeypatch, tmp_path)
    validated = replace(hosted, profile_decision={"validation": {"home": "/validated/claude", "pid": 7}})
    assert live_binding.hosted_home(store, validated) == validated
    partial = replace(hosted, profile_decision={"validation": {"pid": 7}})
    assert live_binding.hosted_home(store, partial).profile_decision == {"validation": {"pid": 7, "home": HIVE_HOME}}


def test_hosted_agent_without_a_join_report_is_never_retired_on_its_home(
    launched: tuple, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    hosted = _hosted(store, old, monkeypatch, tmp_path, report=False)
    assert live_binding.hosted_home(store, hosted) == hosted
    assert live_binding.compare(hosted, _hive_facts(hosted)) == {}
    runtime.bindings = lambda agents: {a.name: _hive_facts(a) for a in agents}
    tick("sw", store, ledger, runtime, 200)
    assert hosted.name not in runtime.killed
    report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), hosted.name))
    assert (report["state"], report["differences"]) == ("matching", {})


WORKER_HOME = "/home/worker/.agentihooks/cx/e35d109f8db94c93/codex"


def _unreported(hive: str) -> AgentRecord:
    """An agent the hub admitted onto ``hive`` as its record stands while its launch report has no answer."""
    return AgentRecord("old", "eng", "one", state="working", pane_id="w2:p9", launched_at=100, hive=hive)


def _worker_facts() -> dict[str, Any]:
    launched = {"harness": "codex", "profile": "engineer", "model": "gpt", "effort": "high", "account": "team"}
    return {**launched, "home": WORKER_HOME, "hooks": True}


@pytest.mark.feature("unreported-start-keeps-its-claim")
def test_tick_keeps_a_started_agent_whose_launch_report_got_no_answer(
    launched: tuple[RedisStore, FakeRuntime, FakeLedger], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import commands
    from scripts.swarm.tick import tick

    store, runtime, ledger = launched
    tick("sw", store, ledger, runtime, 100)
    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    old = next(a for a in store.agents("sw") if a.lane == "eng")
    started = replace(_unreported("stable"), name=old.name, seat=old.seat, started_at=old.started_at)
    started = store.start_execution("sw", started, old.execution_id)
    runtime.bindings = lambda agents: {a.name: _worker_facts() for a in agents if a.name == old.name}
    for late in (False, True):
        if late:
            decision = {
                "harness": "codex",
                "profile": "engineer",
                "profile_decision": {"validation": {"home": WORKER_HOME}},
            }
            assert store.execution_registry.set_launch("sw", started.execution_id, decision)
        tick("sw", store, ledger, runtime, 300 if late else 200)
        report = json.loads(store.redis.hget(store.key("sw", "live-bindings"), old.name))
        assert (report["state"], report["differences"]) == ("matching", {})
        assert old.name not in runtime.killed
        assert store.claimant("sw", "one") == ledger.rows["one"]["claimed_by"] == old.name


@pytest.mark.feature("unreported-start-keeps-its-claim")
@pytest.mark.parametrize("field", ["model", "effort", "account", "hooks", "profile"])
def test_an_unreported_start_still_differs_on_what_its_record_holds(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    agent = live_binding.fill(_unreported("stable"), _worker_facts())
    assert live_binding.compare(agent, _worker_facts()) == {}
    assert list(live_binding.compare(agent, {**_worker_facts(), field: "other"})) == [field]


@pytest.mark.feature("unreported-start-keeps-its-claim")
def test_an_unreported_start_on_this_hive_still_expects_the_profile_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    agent = live_binding.fill(_unreported("controller"), _worker_facts())
    assert list(live_binding.compare(agent, _worker_facts())) == ["home"]


def test_local_agent_without_validation_still_expects_the_profile_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "workstation")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    agent = AgentRecord("old", "eng", "one", harness="claude", profile="engineer", runtime_backend="local")
    facts = {**live_binding.assignment(agent), "home": HIVE_HOME, "hooks": True}
    assert live_binding.compare(agent, facts) == {
        "home": {"expected": str(tmp_path / ".agentihooks" / "profiles" / "engineer" / "claude"), "actual": HIVE_HOME}
    }
    assert live_binding.unknown(agent, facts) == []


def _login_report(path: Path, state: str, home: Path, profile: str = "master", account: str = "team") -> Path:
    validated = {
        "profile": profile,
        "harness": "claude",
        "home": str(home),
        "state": "validated",
        "pid": 7,
        "persona": "persona",
        "sources": "sources",
        "account": account,
    }
    data = {"profile": profile, "harness": "claude", "state": state, "rendered": {"home": str(home)}}
    found = {"validation": validated} if state == "validated" else {"reason": "refused"}
    path.write_text(json.dumps({**data, **found}))
    return path


def _login_master(report: Path, home: str = "", account: str = "") -> AgentRecord:
    pending = {
        "state": "pending",
        "report": str(report),
        "profile": "master",
        "harness": "claude",
        "account": account,
        "model": "sonnet",
        "effort": "low",
    }
    return AgentRecord(
        "master@zz-1",
        "master",
        "master",
        harness="claude",
        profile="master",
        model="opus",
        effort="high",
        account="team",
        profile_decision={"validation": {**pending, **({"home": home} if home else {})}},
    )


def _login_facts(home: Path) -> dict:
    return {
        "harness": "claude",
        "home": str(home),
        "profile": "master",
        "model": "sonnet",
        "effort": "low",
        "account": "team",
        "hooks": True,
    }


def _profile_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> str:
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "operator")
    return str(tmp_path / "operator" / ".agentihooks" / "profiles" / "master" / "claude")


def test_master_launched_on_the_login_home_has_no_home_difference(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _profile_home(monkeypatch, tmp_path)
    login = tmp_path / "master-login-2" / "claude"
    login.mkdir(parents=True)
    master = _login_master(_login_report(tmp_path / "report.json", "validated", login))
    expected = live_binding.assignment(master)
    assert (expected["home"], expected["model"], expected["effort"]) == (str(login.resolve()), "sonnet", "low")
    assert live_binding.compare(master, _login_facts(login)) == {}


@pytest.mark.parametrize("state", ["pending", "failed"])
def test_an_unvalidated_launch_report_keeps_the_profile_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    default = _profile_home(monkeypatch, tmp_path)
    login = tmp_path / "master-login-2" / "claude"
    login.mkdir(parents=True)
    expected = live_binding.assignment(_login_master(_login_report(tmp_path / "report.json", state, login)))
    assert (expected["home"], expected["model"], expected["effort"]) == (default, "sonnet", "low")


@pytest.mark.parametrize("content", [None, "not json", "[]", '{"state": "validated"}'])
def test_an_unreadable_launch_report_keeps_the_profile_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str | None
) -> None:
    default = _profile_home(monkeypatch, tmp_path)
    report = tmp_path / "report.json"
    if content is not None:
        report.write_text(content)
    expected = live_binding.assignment(_login_master(report))
    assert (expected["home"], expected["model"], expected["effort"]) == (default, "sonnet", "low")


@pytest.mark.parametrize("profile, reported, recorded", [("engineer", "team", ""), ("master", "other", "team")])
def test_a_report_of_another_launch_keeps_the_profile_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, profile: str, reported: str, recorded: str
) -> None:
    default = _profile_home(monkeypatch, tmp_path)
    login = tmp_path / "master-login-2" / "claude"
    login.mkdir(parents=True)
    report = _login_report(tmp_path / "report.json", "validated", login, profile, reported)
    assert live_binding.assignment(_login_master(report, account=recorded))["home"] == default


def test_a_recorded_home_is_kept_over_the_launch_report(tmp_path: Path) -> None:
    login, rendered = tmp_path / "login", tmp_path / "rendered"
    login.mkdir()
    rendered.mkdir()
    master = _login_master(_login_report(tmp_path / "report.json", "validated", login), str(rendered))
    assert live_binding.assignment(master)["home"] == str(rendered.resolve())


def test_a_hosted_master_with_a_validated_report_compares_its_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.hive import reports

    monkeypatch.setattr(reports, "host", lambda agent: "hive-1")
    login = tmp_path / "master-login-2" / "claude"
    login.mkdir(parents=True)
    master = _login_master(_login_report(tmp_path / "report.json", "validated", login))
    facts = {**_login_facts(login), "home": str(tmp_path / "elsewhere")}
    assert list(live_binding.compare(master, facts)) == ["home"]
    assert live_binding.unknown(master, facts) == []
