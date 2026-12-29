"""Each agent class has its hives, its login and its Remote Control as settings; a master and a slave stay as they were."""

import argparse
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.context import quota_policy
from scripts import front_door_route, herdr_gc, init_agent, master_logins, terminate_agent
from scripts import master_claude_login as login
from scripts.feature_checks import seat_classes_read
from scripts.routing import claude_ai, master_account, reservation
from scripts.swarm import cli, fresh_proof, naming, quota_handoff, remote_control, seat_classes, seat_spawn
from scripts.swarm.capacity import Account
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import SpawnError
from tests.store_double import StoreDouble
from tests.swarm.test_master_clearance import ENGINEER, MASTER, acting, swarm  # noqa: F401
from tests.swarm.test_runtime import _passed, _resuming, validated
from tests.test_master_current_slot import _launched, _stored, _used, ah, rendered  # noqa: F401

pytestmark = pytest.mark.unit

LIVE = ["class.expert.hives=root", "class.expert.login=slot:3", "class.expert.remote=on"]
ROW = {"hives": "root", "login": "slot:3", "remote": "on"}
EXPERT, SEAT = "expert@a1b2c3-0530", "expert-20@proof"
TITLE = "expert 0530 · expert-20 · proof"
ON_SLOT = ["--route", "claude-ai", front_door_route.CLASS_LOGIN, "slot:3"]


@pytest.fixture(autouse=True)
def lane_named_classes(monkeypatch: pytest.MonkeyPatch) -> None:
    """The class of an agent is the name of its lane unless a test gives a profile its own."""
    monkeypatch.setattr(
        seat_classes.agent_class, "of_agent", lambda lane, profile: naming.TYPES.get(lane, "unclassified")
    )


@pytest.fixture
def slots(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SWARM_HIVE_ID", "hive-a")
    monkeypatch.setattr(login, "logins", lambda: {2: "second", 3: "third"})
    monkeypatch.setattr(login, "drained", lambda account, now: False)


def _as_operator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)


def _config(tmp_path: Path, **classes: dict[str, str]) -> SimpleNamespace:
    return SimpleNamespace(
        slug="proof", repo=str(tmp_path), code="a1b2c3", compact_limit=0, lanes={}, autonomy="delegate", classes=classes
    )


def _runner(tmp_path: Path, choose: Callable[..., tuple[str, str]]) -> tuple[HerdrRuntime, list[list[str]]]:
    seen: list[list[str]] = []

    def run(argv: list[str], **_: object) -> SimpleNamespace:
        seen.append(argv)
        output = "status=started\nroute_status=routed\naccount=third\n"
        return SimpleNamespace(returncode=0, stdout=validated(argv, output), stderr="")

    return HerdrRuntime(home=tmp_path, run=run, choose=choose), seen


def _no_token(*_: object) -> tuple[str, str]:
    pytest.fail("a seat on a login slot asked for a token account")


def _spawn(
    tmp_path: Path,
    row: dict[str, str],
    choose: Callable[..., tuple[str, str]] = _no_token,
    name: str = EXPERT,
    **task: Any,
) -> tuple[list[str], Any]:
    runner, seen = _runner(tmp_path, choose)
    asked = {"id": "expert-20", "title": "proof", "seat": SEAT, "mission": "m", "generation": 1, **task}
    asked |= {"requires_harness": "claude"}
    placed = runner.spawn(_config(tmp_path, expert=row), "expert", name, asked)
    return seen[0], placed


@pytest.mark.feature("seat-classes-by-setting")
@pytest.mark.parametrize(
    ("lane", "runs"),
    [
        ("master", ("any", "slots", "on")),
        ("slave", ("any", "master", "off")),
        *((lane, ("any", "pool", "off")) for lane in ("expert", "dispatch", "eng", "ci", "plan", "review", "operator")),
    ],
)
def test_a_swarm_with_no_class_set_runs_every_class_as_today(lane: str, runs: tuple[str, str, str]) -> None:
    found = seat_classes.settings(SwarmConfig("demo", "/repo", 1, 1), lane)
    assert (found.hives, found.login, found.remote) == runs


@pytest.mark.feature("seat-classes-by-setting")
def test_a_swarm_stored_before_the_setting_reads_no_class_and_an_unknown_key_changes_nothing() -> None:
    store: Any = RedisStore(StoreDouble())
    store.create(SwarmConfig("demo", "/repo", 1, 1))
    store.redis.hdel(store.key("demo", "config"), "classes")
    before = store.config("demo")
    store.redis.hset(store.key("demo", "config"), mapping={"a_later_build": '{"expert": 1}'})
    assert before.classes == {} and store.config("demo") == before


@pytest.mark.feature("seat-classes-by-setting")
@pytest.mark.parametrize("caller", ["operator", "master"])
def test_the_operator_and_a_master_set_a_class_and_read_it_back(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    slots: None,
    caller: str,
) -> None:
    store, ledger = swarm
    acting(monkeypatch, MASTER, "demo") if caller == "master" else _as_operator(monkeypatch)
    assert cli.main(["demo", "set", *LIVE]) == 0
    assert store.config("demo").classes == {"expert": ROW}
    assert json.loads(capsys.readouterr().out.splitlines()[0])["classes"] == {"expert": ROW}
    if caller == "master":
        assert "class.expert.login from unset to slot:3" in ledger.notes[0]
    assert cli.main(["demo", "set", "class.expert.login=", "class.expert.remote="]) == 0
    assert store.config("demo").classes == {"expert": {"hives": "root"}}
    assert cli.main(["demo", "set", "class.expert.hives="]) == 0
    assert store.config("demo").classes == {}


@pytest.mark.feature("seat-classes-by-setting")
@pytest.mark.parametrize(
    ("pair", "why"),
    [
        ("class.Expert.login=pool", "a class name is lowercase letters, digits and dashes"),
        ("class.expert.colour=red", "class.expert.colour is no class setting"),
        ("class.expert.login=token", "takes pool, slots or slot:<N>, not 'token'"),
        ("class.expert.login=slot:x", "takes pool, slots or slot:<N>, not 'slot:x'"),
        ("class.expert.login=slot:0", "master login slot 0 is outside 1 to"),
        ("class.expert.login=slot:99", "master login slot 99 is outside 1 to"),
        ("class.expert.login=slot:1", "login slot 1 holds no claude ai login on this machine"),
        ("class.expert.remote=yes", "takes on or off, not 'yes'"),
        ("class.expert.hives=root,root", "a comma list of distinct hive names"),
        ("class.expert.hives=no hive", "a comma list of distinct hive names"),
        ("class.master.login=pool", "never on a pool token"),
        ("class.master.login=slot:3", "never on a pool token"),
        ("class.slave.login=slots", "a slave runs on the login of its master"),
        ("class.slave.remote=on", "a slave runs on the login of its master"),
    ],
)
def test_a_wrong_class_setting_is_refused_with_the_reason_and_stores_nothing(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    slots: None,
    pair: str,
    why: str,
) -> None:
    store, _ = swarm
    _as_operator(monkeypatch)
    assert cli.main(["demo", "set", "class.expert.remote=on", pair]) == 1
    assert why in capsys.readouterr().err
    assert store.config("demo").classes == {}


@pytest.mark.feature("seat-classes-by-setting")
def test_an_engineer_sets_no_class(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, _ = swarm
    acting(monkeypatch, ENGINEER, "demo")
    with pytest.raises(cli.SwarmError, match="only the operator, a master or the slave of the front door"):
        cli.cmd_set(store, argparse.Namespace(slug="demo", name="", pairs=["class.expert.remote=on"]))
    assert store.config("demo").classes == {}


@pytest.mark.feature("seat-classes-by-setting")
def test_the_hives_of_the_master_class_are_the_master_hives(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, _ = swarm
    _as_operator(monkeypatch)
    assert cli.main(["demo", "set", "class.master.hives=root,lab"]) == 0
    config = store.config("demo")
    assert (config.master_hives, config.classes) == (["root", "lab"], {})
    assert seat_classes.reading(config, "class.master.hives") == "root,lab"
    assert cli.main(["demo", "set", "class.master.hives=any"]) == 0
    assert store.config("demo").master_hives == []


@pytest.mark.feature("seat-classes-by-setting")
def test_the_classes_command_prints_what_is_set_and_what_runs(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, _ = swarm
    _as_operator(monkeypatch)
    store.update("demo", master_hives=["root"], classes={"expert": ROW, "qa": {"remote": "on"}})
    assert cli.main(["demo", "classes"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "master  set hives=root  runs hives=root login=slots remote=on",
        "slave  set nothing  runs hives=any login=master remote=off",
        "expert  set hives=root login=slot:3 remote=on  runs hives=any login=slot:3 remote=on"
        "  a start the hub orders: login=pool remote=off",
        *(f"{name}  set nothing  runs hives=any login=pool remote=off" for name in ("dispatcher", "engineer", "ci")),
        *(f"{name}  set nothing  runs hives=any login=pool remote=off" for name in ("planner", "unclassified")),
        "qa  set remote=on  runs hives=any login=pool remote=off",
    ]


@pytest.mark.feature("seat-classes-by-setting")
def test_a_class_of_a_profile_takes_its_own_row_and_leaves_the_rest_to_its_lane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    declared = {"qa-tester": "qa", "master": "master"}
    monkeypatch.setattr(
        seat_classes.agent_class, "of_agent", lambda lane, profile: declared.get(profile) or naming.TYPES[lane]
    )
    config = SwarmConfig("demo", "/repo", 1, 1, classes={"engineer": {"login": "slots", "remote": "on"}})
    assert seat_classes.settings(config, "eng", "qa-tester") == seat_classes.Settings("qa", "any", "slots", "on")
    own = replace(config, classes={**config.classes, "qa": {"login": "pool"}})
    assert seat_classes.settings(own, "eng", "qa-tester") == seat_classes.Settings("qa", "any", "pool", "on")
    assert seat_classes.settings(config, "eng", "master").name == "engineer"


@pytest.mark.feature("seat-classes-by-setting")
def test_an_expert_on_a_slot_starts_as_a_master_does_with_remote_control_under_its_own_title(
    tmp_path: Path, slots: None
) -> None:
    argv, placed = _spawn(tmp_path, ROW)
    rc = ["--remote-control", TITLE, "--remote-control-session-name-prefix", "hive-a"]
    assert _passed(argv)[:8] == [*ON_SLOT, *rc]
    assert argv[argv.index("--title") + 1] == TITLE
    assert (placed.route_kind, placed.account) == ("interactive", "third")
    assert placed.remote_control == {"state": "on", "detail": TITLE}


@pytest.mark.feature("seat-classes-by-setting")
def test_an_expert_with_no_setting_keeps_the_pool_and_no_remote_control(tmp_path: Path, slots: None) -> None:
    argv, placed = _spawn(tmp_path, {}, lambda *_: ("claude", "open"))
    assert not {"claude-ai", "--remote-control", front_door_route.CLASS_LOGIN} & set(argv) and "--title" not in argv
    assert (placed.route_kind, placed.remote_control) == ("subscription", {})


@pytest.mark.feature("seat-classes-by-setting")
def test_remote_control_without_a_login_slot_says_it_is_off(tmp_path: Path, slots: None) -> None:
    argv, placed = _spawn(tmp_path, {"remote": "on"}, lambda *_: ("claude", "open"))
    assert "--remote-control" not in argv and "--title" not in argv
    assert placed.remote_control == {"state": "off", "detail": "flag"}


@pytest.mark.feature("seat-classes-by-setting")
def test_a_start_the_hub_ordered_keeps_the_account_of_its_order(tmp_path: Path, slots: None) -> None:
    launch = {"profile": "expert", "harness": "claude", "account": "pool-account", "model": "fable", "effort": "xhigh"}
    argv, placed = _spawn(
        tmp_path, ROW, lambda *_: ("claude", "open"), admitted_execution_id="e1", launch_assignment=launch
    )
    assert _passed(argv)[:2] == ["--route", "pool-account"]
    assert (placed.route_kind, placed.remote_control["state"]) == ("subscription", "off")


@pytest.mark.feature("seat-classes-by-setting")
def test_a_seat_on_a_slot_waits_while_every_stored_login_is_used_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, slots: None
) -> None:
    monkeypatch.setattr(login, "drained", lambda account, now: True)
    with pytest.raises(SpawnError, match=seat_classes.NO_ROOM) as waited:
        _spawn(tmp_path, ROW)
    assert seat_spawn.room_refused(waited.value)
    monkeypatch.setattr(login, "drained", lambda account, now: account == "third")
    assert _passed(_spawn(tmp_path, ROW)[0])[:4] == ON_SLOT


@pytest.mark.feature("seat-classes-by-setting")
@pytest.mark.parametrize(("name", "title"), [(EXPERT, TITLE), ("expert@a1b2c3-0531", TITLE.replace("0530", "0531"))])
def test_a_resume_and_a_successor_keep_the_slot_and_the_title_of_the_lineage(
    tmp_path: Path, slots: None, name: str, title: str
) -> None:
    runner, config, agent, seen = _resuming(tmp_path, "c0ffee", "claude")
    config.slug, config.classes = "proof", {"expert": ROW}
    record = replace(agent, name=name, lane="expert", task="expert-20", seat=SEAT, profile="expert", effort="xhigh")
    placed = runner.resume(config, record, "resume")
    assert _passed(seen["runs"][0])[:4] == ON_SLOT
    assert placed.remote_control == {"state": "on", "detail": title}
    _, started = _spawn(tmp_path, ROW, name=name)
    assert started.remote_control == placed.remote_control


@pytest.mark.feature("seat-classes-by-setting")
@pytest.mark.parametrize("seat", ["master@proof", "master-2@proof"])
def test_a_master_start_carries_no_class_flag(tmp_path: Path, slots: None, seat: str) -> None:
    runner, seen = _runner(tmp_path, _no_token)
    config = _config(tmp_path, expert=ROW)
    config.lanes = {"master": {"agent": "claude"}}
    placed = runner.spawn(config, "master", "master@a1b2c3-0002", {"id": "master", "title": "proof", "seat": seat})
    number = 1 if seat == "master@proof" else 2
    assert _passed(seen[0])[:4] == ["--route", "claude-ai", "--remote-control", f"master {number} · proof"]
    assert front_door_route.CLASS_LOGIN not in seen[0]
    assert placed.remote_control == {"state": "on", "detail": f"master {number} · proof"}


@pytest.mark.feature("seat-classes-by-setting")
def test_the_class_login_drops_the_pool_route_and_the_bare_fallback() -> None:
    flags = ["--route", "worker", "--agentihooks-fallback-bare", "--model", "fable"]
    placed = front_door_route.check("expert", EXPERT, flags, "claude", "slot:3")
    assert placed == [*ON_SLOT, "--model", "fable"]
    assert front_door_route.check("expert", EXPERT, placed) == placed
    assert front_door_route.check("expert", EXPERT, flags, "claude", "pool") == flags
    assert front_door_route.check("expert", EXPERT, flags, "codex", "slot:3") == flags
    assert front_door_route.check("master", "master 1 · rig", flags) == ["--route", "claude-ai", "--model", "fable"]
    assert front_door_route.check("master", "slave@a1b2c3-0002", flags) == flags


@pytest.mark.feature("seat-classes-by-setting")
def test_the_launcher_of_a_seat_on_a_slot_carries_no_bare_fallback(tmp_path: Path) -> None:
    spec = init_agent.AgentSpec(agent="claude", fallback_bare=True, profile="expert", title=TITLE)
    command, _ = init_agent._agent_command(spec, tmp_path / "report", EXPERT, [*ON_SLOT], {}, tmp_path)
    assert "--agentihooks-fallback-bare" not in command
    assert command[command.index("--route") : command.index("--route") + 4] == ON_SLOT


@pytest.mark.feature("seat-classes-by-setting")
@pytest.mark.parametrize(("held", "first"), [("slot:3", 3), ("slots", 0)])
def test_the_launch_claims_a_login_as_a_master_does_from_the_slot_of_its_class(
    monkeypatch: pytest.MonkeyPatch, held: str, first: int
) -> None:
    from scripts import install

    environ = {"AGENTIHOOKS_PROFILE": "expert", "AGENTIHOOKS_AGENT_NAME": EXPERT}
    front, passed = Mock(return_value=(environ, "third", 3)), list[list[str]]()
    monkeypatch.setattr(claude_ai, "_front", front)
    monkeypatch.setattr(claude_ai, "prepare", lambda *_: pytest.fail("a seat on a slot starts without its claim"))
    monkeypatch.setattr("scripts.hive.account_slots.execute", lambda harness, account, child, invoke: invoke(child))
    monkeypatch.setattr(claude_ai.launch_override, "execvpe", lambda harness, argv, env: passed.append(argv))
    monkeypatch.setattr(install, "_write_route_report", Mock())
    claude_ai.launch_claude("claude", [front_door_route.CLASS_LOGIN, held, "--name", TITLE], environ, "")
    assert front.call_args.args[2:] == ((first,) if first else ())
    assert front_door_route.CLASS_LOGIN not in passed[0] and held not in passed[0]


@pytest.mark.feature("seat-classes-by-setting")
def test_a_start_from_slot_three_moves_to_the_next_slot_when_its_week_is_used_and_leaves_the_masters_slot(
    rendered: Path,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _stored(1, 2, 3)
    environ = {"AGENTIHOOKS_AGENT_NAME": EXPERT, "CLAUDE_CONFIG_DIR": str(rendered)}

    def started() -> int:
        target, _ = login.prepare(environ, rendered.parent, first=3)
        login.release(target, environ)
        return login._number(target)

    _used(monkeypatch, {1: 10.0, 2: 10.0, 3: 10.0})
    assert (started(), _launched(rendered)) == (3, 1)
    _used(monkeypatch, {1: 10.0, 2: 10.0, 3: 99.0})
    assert (started(), _launched(rendered)) == (1, 1)
    _used(monkeypatch, {1: 99.0, 2: 99.0, 3: 99.0})
    with pytest.raises(login.LoginRefused):
        started()


@pytest.mark.feature("seat-classes-by-setting")
def test_an_expert_on_a_slot_keeps_no_master_off_that_login(monkeypatch: pytest.MonkeyPatch) -> None:
    _stored(2, 3)
    held = {2: {"master@a1b2c3-0001": 1}, 3: {EXPERT: 2}}
    monkeypatch.setattr(login, "holders", lambda folder: held[3 if folder == login.root(3) else 2])
    assert login.free("master@a1b2c3-0002") == ["threeatexample_com"]
    held[3]["master@a1b2c3-0003"] = 3
    assert login.free("master@a1b2c3-0002") == []


@pytest.mark.feature("seat-classes-by-setting")
def test_a_worker_on_the_slot_account_of_an_expert_runs_to_its_own_line_and_not_to_70_percent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from hooks.context import account_sessions
    from scripts.swarm_v2 import quota

    store: Any = RedisStore(StoreDouble())
    store.create(SwarmConfig("demo", "/repo", 1, 1, classes={"expert": ROW}))
    for name, lane, seat, account in (
        ("master@a1b2c3-0001", "master", "master@demo", "second"),
        (EXPERT, "expert", "expert-20@demo", "third"),
    ):
        record = AgentRecord(name, lane, lane, seat=seat, harness="claude", account=account, route_kind="interactive")
        store.put_agent("demo", record)
        store.seats.occupy(seat, name, 1)
    monkeypatch.setattr("scripts.swarm.store.connect", lambda *_: store)
    monkeypatch.setattr(master_logins, "left", lambda *_: 80.0)
    gate = reservation.slot_gate("claude", {})
    assert gate.answered and [each.slug for each in master_account.load_live({})] == ["second"]
    assert gate.closes("second", 25.0) and not gate.closes("third", 25.0)

    for name in ("AH_ROUTE_API", "AGENTIHOOKS_TARGET"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", ENGINEER)
    monkeypatch.setattr(quota_policy, "_session_windows", lambda _: (75.0, None))
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda _: "third")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda _: {})
    monkeypatch.setattr(quota_policy, "_other_accounts", lambda *_: [quota_policy.Candidate("spare", 30.0, 0, 0.0, 6)])
    monkeypatch.setattr(quota_policy, "_api_accounts", lambda _: [])
    assert quota_policy.evaluate("s") is None
    line = quota_handoff.Thresholds()
    worked = Account("claude", "third", "OPEN", 1, None, 25.0)
    assert not quota_handoff.trigger(worked, line)
    assert not quota_handoff.trigger(replace(worked, week_left=11.0), line)
    assert quota_handoff.trigger(replace(worked, week_left=10.0), line)


@pytest.mark.feature("seat-classes-by-setting")
def test_a_titled_expert_session_is_found_by_its_agent_name(monkeypatch: pytest.MonkeyPatch) -> None:
    process: Any = SimpleNamespace(argv=["claude", "--name", TITLE], ppid=1, pid=2)
    monkeypatch.setattr(terminate_agent, "agent_environ", lambda *_: (EXPERT,))
    assert terminate_agent._name(process, Path("/proc"), {}) == EXPERT
    process.argv[2] = "notes of the day"
    assert terminate_agent._name(process, Path("/proc"), {}) == "notes of the day"
    assert herdr_gc.SWEPT_TAB.fullmatch(naming.pane_label(TITLE))
    assert not herdr_gc.SWEPT_TAB.fullmatch(naming.pane_label("notes 0530 of the day"))


@pytest.mark.feature("seat-classes-by-setting")
@pytest.mark.parametrize(("row", "recorded"), [(ROW, True), ({}, False)])
def test_a_remote_control_failure_is_kept_for_a_class_that_has_it(
    monkeypatch: pytest.MonkeyPatch, row: dict[str, str], recorded: bool
) -> None:
    store: Any = RedisStore(StoreDouble())
    store.create(SwarmConfig("demo", "/repo", 1, 1, classes={"expert": row} if row else {}))
    monkeypatch.setattr(remote_control, "connect", lambda environ=None: store.redis)
    environ = {"AGENTIHOOKS_SWARM": "demo", "AGENTIHOOKS_AGENT_NAME": EXPERT, "AGENTIHOOKS_SWARM_LANE": "expert"}
    assert remote_control.on_notification({"message": "Remote Control failed"}, environ) is recorded
    assert list(remote_control.failures(store, "demo")) == ([EXPERT] if recorded else [])


@pytest.mark.feature("seat-classes-by-setting")
@pytest.mark.parametrize("fault", ["", "takes an empty slot", "gives every start the pool"])
def test_the_registered_check_passes_and_fails_once_the_table_breaks(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    assert fresh_proof.CHECKS["seat-classes-read"] is seat_classes_read.read
    if fault == "takes an empty slot":
        monkeypatch.setitem(seat_classes.CHECKS, "login", lambda key, value: None)
    if fault == "gives every start the pool":
        monkeypatch.setattr(seat_classes, "slotted", lambda held: False)
    assert seat_classes_read.read() is (fault == "")
