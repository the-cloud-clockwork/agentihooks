import json
import os
from pathlib import Path
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm import cli, live_binding, take_master
from scripts.swarm.store import AgentRecord
from scripts.swarm.tick import tick
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_close import closing  # noqa: F401

DOC = "# Handoff v2\n## Next\nRead the saved proof.\n## Read first\nNone\n"


@pytest.fixture
def taker(env, monkeypatch, tmp_path):  # noqa: F811
    store, ledger, rt = env
    from hooks.proc import Process

    named = []
    monkeypatch.setattr(take_master.process, "local_namespace", lambda: "boot/pidns")
    monkeypatch.setattr(
        take_master, "processes", lambda: {4242: Process(4242, 1, 4242, 4242, 100, "S", "codex", ("codex",))}
    )
    monkeypatch.setattr(take_master, "PROC", tmp_path / "no-proc")
    ledger.calls, ledger.is_closed = [], False
    ledger.closed = lambda slug: ledger.is_closed
    ledger.reopen = lambda slug, by: ledger.calls.append(("reopened", slug, by))
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.setattr(take_master, "agent_pid", lambda: 4242)
    monkeypatch.setattr(take_master, "harness_of", lambda pid: "codex")
    monkeypatch.setattr(take_master, "name_session", lambda pid, name: named.append((pid, name)) or 1)
    run("sw", "create", "--repo", "/repo", "--max-eng-agents", "0", "--max-ci-agents", "0")
    return store, ledger, rt, named


def _masters(store):
    return [(a.name, a.seat, a.harness) for a in store.agents("sw") if a.lane == "master"]


def test_take_master_seats_this_session_and_names_it(taker, capsys):
    store, _, rt, named = taker
    assert run("sw", "take-master") == 0
    assert _masters(store) == [("master@a1b2c3-0001", "master@sw", "codex")]
    assert store.seats.occupant("master@sw").occupant == "master@a1b2c3-0001"
    assert named == [(4242, "master@a1b2c3-0001")]
    assert rt.masters == []


def test_take_master_writes_a_durable_seat_record_for_each_live_session(taker):
    from hooks.context import broadcast, master_coding

    broadcast.register_session("session-a", 4242, "/repo", "codex")
    assert run("sw", "take-master") == 0
    seat = json.loads(master_coding.seat_path("session-a").read_text())
    assert seat == {"slug": "sw", "name": "master@a1b2c3-0001"}
    assert master_coding.is_master("session-a")


def test_take_master_records_the_model_and_effort_the_session_launched_with(taker, monkeypatch):
    store, _, _, _ = taker
    argv = ("codex", "-m", "gpt-6.1-sol", "-c", 'model_reasoning_effort="high"')
    monkeypatch.setattr(take_master, "harness_of", lambda pid: "codex" if pid == 4242 else "claude")
    monkeypatch.setattr(take_master, "argv_of", lambda pid: argv if pid == 4242 else ())
    assert run("sw", "take-master") == 0
    [master] = [a for a in store.agents("sw") if a.lane == "master"]
    assert (master.harness, master.model, master.effort) == ("codex", "gpt-6.1-sol", "high")
    assert master.started_at > 0


@pytest.mark.feature("master-route-writers-keep-the-route")
@pytest.mark.parametrize(
    ("names", "route_kind"),
    [
        (b"AH_ROUTE_INTERACTIVE_home=1", "interactive"),
        (b"AH_ROUTE_API=1", "api"),
        (b"AH_CC_TOKEN_alpha=set", "subscription"),
        (b"PATH=/bin", "subscription"),
    ],
)
def test_take_master_records_the_route_its_process_environment_names(
    taker: tuple[Any, ...], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, names: bytes, route_kind: str
) -> None:
    store = taker[0]
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    (proc / "4242" / "environ").write_bytes(names + b"\0HOME=/home/taker\0")
    monkeypatch.setattr(take_master, "PROC", proc)
    assert run("sw", "take-master") == 0
    [master] = [a for a in store.agents("sw") if a.lane == "master"]
    assert master.route_kind == route_kind


def test_take_master_reads_the_harness_from_the_binding_when_the_process_names_none(taker, monkeypatch):
    store, _, _, _ = taker
    monkeypatch.setattr(take_master, "harness_of", lambda pid: "")
    monkeypatch.setattr(take_master, "launch_of", lambda pid: ("cx", {"harness": "codex"}))
    assert run("sw", "take-master") == 0
    [master] = [a for a in store.agents("sw") if a.lane == "master"]
    assert (master.harness, master.account) == ("codex", "cx")


def test_take_master_reads_no_model_when_neither_process_nor_binding_names_a_harness(taker, monkeypatch):
    store, _, _, _ = taker
    monkeypatch.setattr(take_master, "harness_of", lambda pid: "")
    monkeypatch.setattr(take_master, "launch_of", lambda pid: ("", {}))
    monkeypatch.setattr(take_master.launch_model, "configured", lambda harness: {"model": "opus", "effort": "max"})
    assert run("sw", "take-master") == 0
    [master] = [a for a in store.agents("sw") if a.lane == "master"]
    assert (master.harness, master.model, master.effort) == ("", "", "")


def test_take_master_records_the_mounted_profile(taker, monkeypatch):
    store, _, _, _ = taker
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "master")
    assert run("sw", "take-master") == 0
    assert next(a for a in store.agents("sw") if a.lane == "master").profile == "master"


def test_take_master_keeps_an_unreported_profile_empty(taker, monkeypatch):
    store, _, _, _ = taker
    monkeypatch.delenv("AGENTIHOOKS_PROFILE", raising=False)
    assert run("sw", "take-master") == 0
    assert next(a for a in store.agents("sw") if a.lane == "master").profile == ""


def _mounted_session(tmp_path, monkeypatch, report=None):
    home = tmp_path / "master" / "claude"
    home.mkdir(parents=True)
    hooks = {event: [{"hooks": [{"type": "command", "command": "python3 -m hooks"}]}] for event in live_binding.EVENTS}
    (home / "settings.json").write_text(json.dumps({"hooks": hooks}))
    validation = {
        "profile": "master",
        "harness": "claude",
        "home": str(home.resolve()),
        "state": "validated",
        "pid": 4242,
        "account": "team",
        "model": "opus",
        "effort": "high",
    }
    path = tmp_path / "profile-report.json"
    report = {
        "profile": "master",
        "harness": "claude",
        "state": "validated",
        "validation": validation,
        **(report or {}),
    }
    path.write_text(json.dumps(report))
    root = tmp_path / "proc" / "4242"
    root.mkdir(parents=True)
    (root / "comm").write_text("claude")
    (root / "cmdline").write_bytes(b"claude\0--model\0opus\0--effort\0high\0")
    (root / "environ").write_bytes(
        f"CLAUDE_CONFIG_DIR={home}\0AGENTIHOOKS_PROFILE=master\0AGENTIHOOKS_PROFILE_REPORT={path}\0"
        "AH_CC_TOKEN_team=private-value\0".encode()
    )
    monkeypatch.setattr(take_master, "PROC", tmp_path / "proc")
    monkeypatch.setattr(take_master, "harness_of", lambda pid: "claude")
    monkeypatch.setattr(take_master, "argv_of", lambda pid: ("claude", "--model", "sonnet", "--effort", "low"))
    monkeypatch.setenv("AGENTIHOOKS_PROFILE", "engineer")
    return tmp_path / "proc", validation


def _master(store):
    return next(a for a in store.agents("sw") if a.lane == "master")


def test_take_master_records_the_canary_validated_binding_and_routed_account(taker, tmp_path, monkeypatch):
    store, _, _, _ = taker
    proc, validation = _mounted_session(tmp_path, monkeypatch)
    assert run("sw", "take-master") == 0
    master = _master(store)
    fields = (master.profile, master.harness, master.model, master.effort, master.account)
    assert fields == ("master", "claude", "opus", "high", "team")
    assert master.profile_decision == {"validation": validation}
    facts = live_binding.read(master, 4242, proc)
    assert live_binding.record(store, "sw", master, facts, 1) == {}
    assert live_binding.findings(store, "sw") == []
    assert "private-value" not in json.dumps(master.__dict__)


@pytest.mark.parametrize("report", [{"state": "pending"}, {"state": "failed"}, {"validation": {"pid": 9}}])
def test_a_canary_state_not_validated_for_this_session_is_not_recorded(taker, tmp_path, monkeypatch, report):
    store, _, _, _ = taker
    _mounted_session(tmp_path, monkeypatch, report)
    assert run("sw", "take-master") == 0
    master = _master(store)
    fields = (master.profile, master.harness, master.model, master.effort, master.account)
    assert fields == ("engineer", "claude", "sonnet", "low", "team")
    assert master.profile_decision == {}


@pytest.mark.parametrize(
    "environ", [b"", b"AGENTIHOOKS_PROFILE_REPORT=/missing/report.json\0", b"AGENTIHOOKS_PROFILE_REPORT=\0"]
)
def test_a_session_without_a_readable_canary_state_records_its_routed_account(taker, tmp_path, monkeypatch, environ):
    store, _, _, _ = taker
    _mounted_session(tmp_path, monkeypatch)
    (tmp_path / "proc" / "4242" / "environ").write_bytes(environ + b"AH_CC_TOKEN_team=private-value\0")
    assert run("sw", "take-master") == 0
    master = _master(store)
    assert (master.profile, master.account, master.profile_decision) == ("engineer", "team", {})


@pytest.mark.parametrize(
    "report", [{"profile": "master"}, {"state": "validated"}, {"state": "validated", "validation": {}}]
)
def test_a_malformed_canary_state_is_not_recorded(taker, tmp_path, monkeypatch, report):
    store, _, _, _ = taker
    _mounted_session(tmp_path, monkeypatch)
    (tmp_path / "profile-report.json").write_text(json.dumps(report))
    assert run("sw", "take-master") == 0
    master = _master(store)
    assert (master.profile, master.account, master.profile_decision) == ("engineer", "team", {})


def test_a_session_with_no_live_process_records_no_account(taker):
    store, _, _, _ = taker
    assert run("sw", "take-master") == 0
    assert (_master(store).account, _master(store).profile_decision) == ("", {})


def test_argv_of_reads_a_process_command_line():
    own = Path("/proc/self/cmdline").read_bytes().split(b"\0")
    assert take_master.argv_of(os.getpid()) == tuple(arg.decode() for arg in own if arg)
    assert take_master.argv_of(2**22 + 1) == ()


@pytest.mark.parametrize("carried", ["s-261007-104655", "master@d44a5a-0001", "engineer@a1b2c3-0004"])
def test_a_session_carrying_another_name_is_seated_under_a_minted_master_name(taker, monkeypatch, carried):
    store, _, _, named = taker
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", carried)
    assert run("sw", "take-master") == 0
    assert _masters(store) == [("master@a1b2c3-0001", "master@sw", "codex")]
    assert named == [(4242, "master@a1b2c3-0001")]
    assert store.names.resolve(carried) == "master@a1b2c3-0001"


def test_a_session_already_named_as_this_swarms_master_keeps_its_name(taker, monkeypatch):
    store, _, _, named = taker
    name = store.next_name("sw", "master")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    assert run("sw", "take-master") == 0
    assert _masters(store) == [(name, "master@sw", "codex")]
    assert named == [(4242, name)]


def test_a_master_retaking_its_own_seat_keeps_its_record_and_name(taker, monkeypatch):
    store, _, rt, named = taker
    name = store.next_name("sw", "master")
    store.put_agent("sw", AgentRecord(name, "master", "master", seat="master@sw"))
    rt.live.add(name)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    assert run("sw", "take-master") == 0
    assert rt.killed == [] and named == [(4242, name)]
    assert _masters(store) == [(name, "master@sw", "codex")]
    assert store.redis.lrange(store.key("sw", "history"), 0, -1) == []


def test_a_hand_taken_master_under_its_session_name_is_renamed_without_killing_itself(taker, monkeypatch):
    store, _, rt, named = taker
    store.put_agent("sw", AgentRecord("s-261007-104655", "master", "master", seat="master@sw"))
    rt.live.add("s-261007-104655")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "s-261007-104655")
    assert run("sw", "take-master") == 0
    assert rt.killed == []
    assert _masters(store) == [("master@a1b2c3-0001", "master@sw", "codex")]
    assert store.seats.occupant("master@sw").occupant == "master@a1b2c3-0001"


def test_take_master_refuses_while_another_master_is_live(taker, capsys):
    store, _, rt, named = taker
    run("sw", "start")
    assert run("sw", "take-master") == 1
    assert "master@a1b2c3-0001 is the live master" in capsys.readouterr().err
    assert [m[0] for m in _masters(store)] == ["master@a1b2c3-0001"]
    assert rt.killed == [] and named == []


def test_replace_retires_the_live_master_first(taker):
    store, _, rt, named = taker
    run("sw", "start")
    assert run("sw", "take-master", "--replace") == 0
    assert rt.killed == ["master@a1b2c3-0001"]
    assert _masters(store) == [("master@a1b2c3-0002", "master@sw", "codex")]
    assert store.seats.occupant("master@sw").occupant == "master@a1b2c3-0002"


@pytest.mark.feature("master-operator-grace-window")
def test_replace_is_held_while_the_operator_messaged_the_live_master_in_the_last_300_seconds(
    taker, monkeypatch, capsys
):
    from scripts.swarm import idle

    store, _, rt, named = taker
    run("sw", "start")
    idle.prompted(store.redis, "sw", "master@a1b2c3-0001", 0)
    monkeypatch.setattr(cli, "now_ms", lambda: 299_000)
    assert run("sw", "take-master", "--replace") == 1
    assert "stays in its seat: the operator messaged it inside the last 300s" in capsys.readouterr().err
    assert [m[0] for m in _masters(store)] == ["master@a1b2c3-0001"]
    assert rt.killed == [] and named == []


@pytest.mark.feature("master-operator-grace-window")
def test_replace_proceeds_301_seconds_after_the_operator_messaged_the_live_master(taker, monkeypatch):
    from scripts.swarm import idle

    store, _, rt, named = taker
    run("sw", "start")
    idle.prompted(store.redis, "sw", "master@a1b2c3-0001", 0)
    monkeypatch.setattr(cli, "now_ms", lambda: 301_000)
    assert run("sw", "take-master", "--replace") == 0
    assert rt.killed == ["master@a1b2c3-0001"]
    assert _masters(store) == [("master@a1b2c3-0002", "master@sw", "codex")]


def test_a_dead_master_record_is_dropped_without_replace(taker):
    store, _, rt, _ = taker
    store.put_agent("sw", AgentRecord(store.next_name("sw", "master"), "master", "master", seat="master@sw"))
    assert run("sw", "take-master") == 0
    assert [m[0] for m in _masters(store)] == ["master@a1b2c3-0002"]


def test_take_master_traces_the_priming_it_printed_into_this_session(
    taker: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import injection_trace

    store, _, _, _ = taker
    store.culture.set("sw", "- merge fast", by="operator")
    store.memory.learn("master@sw", "m0", "keep the ledger current", 1)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "sess-master")
    assert run("sw", "take-master") == 0
    rows = [(r["layer"], r["source"], r["text"]) for r in injection_trace.trace("sess-master")]
    assert rows == []


def test_take_master_prints_the_swarm_repo_peer_and_autonomy(taker, capsys):
    store, _, _, _ = taker
    store.set_peer("sw", "other-swarm")
    run("sw", "set", "autonomy=full")
    capsys.readouterr()
    assert run("sw", "take-master") == 0
    out = capsys.readouterr().out
    assert "working over the repo /repo" in out
    assert "master@other-swarm" in out
    assert "This swarm runs at full autonomy" in out


def test_take_master_outside_a_claude_session_traces_nothing(taker, monkeypatch):
    from hooks import config

    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    taker[0].culture.set("sw", "- merge fast", by="operator")
    assert run("sw", "take-master") == 0
    assert not (config.AGENTIHOOKS_HOME / "injections").exists()


def test_take_master_reopens_a_closed_ledger_and_runs_a_stopped_swarm(taker):
    store, ledger, _, _ = taker
    store.update("sw", state="stopped")
    ledger.is_closed = True
    assert run("sw", "take-master") == 0
    assert ledger.calls == [("reopened", "sw", "master@a1b2c3-0001")]
    assert store.config("sw").state == "running"


def test_take_master_on_a_stopped_swarm_writes_the_timer_with_the_installed_entry_point(taker, monkeypatch):
    store, _, _, _ = taker
    written = []
    monkeypatch.setattr(cli.timer, "entry_point", lambda: "/installed/bin/agentihooks")
    monkeypatch.setattr(cli.timer, "ensure", lambda binary: written.append(binary) or True)
    store.update("sw", state="stopped")
    assert run("sw", "take-master") == 0
    assert written == ["/installed/bin/agentihooks"]


def test_an_open_ledger_and_a_paused_swarm_stay_as_they_are(taker):
    store, ledger, _, _ = taker
    assert run("sw", "take-master") == 0
    assert ledger.calls == []
    assert store.config("sw").state == "paused"


def test_take_master_prints_the_full_master_priming(taker: Any, capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.swarm import prompt

    store, _, _, _ = taker
    store.culture.set("sw", "Keep the record straight", by="operator")
    store.memory.learn("master@sw", "master@a1b2c3-0000", "Answer the operator first", 1)
    store.memory.add_recap("master@sw", "master@a1b2c3-0000", "master", "Left the docs task waiting on review", 1)
    store.put_handoff("sw", "master", "Continue from the master handoff notes", "master@sw")
    capsys.readouterr()
    assert run("sw", "take-master") == 0
    out = capsys.readouterr().out
    assert out.startswith("You are master@a1b2c3-0001, the master of swarm sw")
    for part in (
        "Keep the record straight",
        "Answer the operator first",
        "Left the docs task waiting on review",
        "Continue from the master handoff notes",
    ):
        assert part not in out, part
    for part in ("Your standing duties:", "Never write to the operator first", prompt.SEAT_BRIEF):
        assert part in out, part
    assert store.handoff("sw", "master") == ""


def test_the_tick_sees_the_taken_master_and_spawns_no_second_one(taker):
    store, ledger, rt, _ = taker
    store.update("sw", state="running")
    run("sw", "take-master")
    rt.live.add("master@a1b2c3-0001")
    for at in (1, 10**12):
        tick("sw", store, ledger, rt, at)
    assert rt.masters == []
    assert [m[0] for m in _masters(store)] == ["master@a1b2c3-0001"]


def test_close_retires_the_taken_master(closing, monkeypatch):  # noqa: F811
    from hooks.proc import Process

    store, ledger, rt, _ = closing
    monkeypatch.setattr(cli, "routed", lambda **kwargs: rt)
    monkeypatch.setattr(take_master.process, "local_namespace", lambda: "boot/pidns")
    monkeypatch.setattr(
        take_master, "processes", lambda: {4242: Process(4242, 1, 4242, 4242, 100, "S", "claude", ("claude",))}
    )
    ledger.closed = lambda slug: False
    monkeypatch.setattr(take_master, "agent_pid", lambda: 4242)
    monkeypatch.setattr(take_master, "harness_of", lambda pid: "claude")
    monkeypatch.setattr(take_master, "name_session", lambda pid, name: 1)
    assert run("sw", "take-master", "--replace") == 0
    rt.live.add("master@a1b2c3-0002")
    assert run("sw", "close", "--now") == 0
    assert "master@a1b2c3-0002" in rt.killed
    assert store.agents("sw") == []


def test_an_unregistered_session_without_a_name_is_refused(taker, monkeypatch, capsys):
    store, _, _, _ = taker
    monkeypatch.setattr(take_master, "name_session", lambda pid, name: 0)
    assert run("sw", "take-master") == 1
    assert capsys.readouterr().err == (
        "swarm: this session is not registered with agentihooks, so the tick could not see it as master\n"
    )
    assert _masters(store) == []


def test_the_open_master_transfer_moves_to_the_new_occupant(taker, monkeypatch, capsys):
    store, _, rt, _ = taker
    dead = AgentRecord(store.next_name("sw", "master"), "master", "master", seat="master@sw")
    store.seats.occupy(dead.seat, dead.name, 1)
    store.put_handoff("sw", "master", DOC, "master@sw")
    row = transfers.record(store, "sw", dead, "recycle", DOC, 1)
    transfers.attach(store, "sw", dead)
    transfers.failed(store, "sw", dead)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "s-261007-104655")
    capsys.readouterr()
    assert run("sw", "take-master") == 0
    [open_row] = [r for r in transfers.list_transfers(store, "sw") if r.get("retry_of") == row["id"]]
    assert open_row["successor"] == "master@a1b2c3-0002"
    assert f"confirm-handoff {open_row['id']} --next" in capsys.readouterr().out
    rt.live.add("master@a1b2c3-0002")
    [master] = [a for a in store.agents("sw") if a.lane == "master"]
    confirmed = transfers.confirm(store, "sw", open_row["id"], master, "Read the saved proof.", 2)
    assert confirmed["continuity"]["by"] == "master@a1b2c3-0002"


def test_cli_parses_take_master():
    args = cli.build_parser().parse_args(["sw", "take-master", "--replace"])
    assert (args.command, args.replace) == ("take-master", True)


def test_taken_local_master_has_runtime_authority_and_can_pause(taker, monkeypatch):
    from scripts.swarm_v2.runtime.commands import Commands, Principal, Role

    store, _, _, _ = taker
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    assert run("sw", "take-master") == 0
    master = next(a for a in store.agents("sw") if a.lane == "master")
    registered = store.execution_registry.occupants("sw").get(master.seat)
    assert registered is not None
    assert registered == master
    assert master.execution_id and master.generation == 1
    principal = Principal(master.name, Role.MASTER, master.execution_id, master.generation)
    commands = Commands(store, [], lambda slug, credential: principal)
    assert commands.controls("sw", master.seat, "") is not None
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", master.name)
    assert run("sw", "pause") == 0
    assert store.config("sw").state == "paused"
