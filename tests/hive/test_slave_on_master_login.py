"""A Claude slave runs on the stored claude ai login of its master or waits with the reason, never on another account."""

from dataclasses import replace
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.hive import launch, placement, placement_waits
from scripts.swarm import resume, runtime, seat_spawn, slave_login
from scripts.swarm.capacity import Account
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import SpawnError
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_controller_launch import write_hive
from tests.hive.test_master_fallback_launch import master
from tests.hive.test_master_no_token_seat import LOGINS
from tests.store_double import StoreDouble
from tests.swarm.test_every_master_route import _passed, _runner
from tests.swarm.test_outage_resume import RecoveringRuntime
from tests.swarm.test_runtime import _resuming

pytestmark = pytest.mark.unit
SEATS = ["slave@fixture", "slave-2@fixture"]


def assigned(account: str, harness: str = "claude") -> dict[str, str]:
    return {"harness": harness, "profile": "master", "model": "opus", "effort": "high", "account": account}


def slave_task(setup: Any, account: str, seat: str = SEATS[0]) -> dict[str, Any]:
    master(setup)
    return {"id": "slave", "seat": seat, "hive": "remote", "launch_assignment": assigned(account)}


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize("seat", SEATS)
@pytest.mark.parametrize("account", ["current", "spare"])
def test_a_slave_is_placed_on_the_login_of_its_master_while_workers_are_refused_there(
    setup: Any, seat: str, account: str
) -> None:
    task = slave_task(setup, account, seat)
    write_hive(setup, excluded=[], ui="yes", master_logins=LOGINS)
    setup.herdr._quota_accounts = [
        Account("claude", "account", "room", 0, 80, 80, 6),
        Account("claude", account, "CLOSED", 0, 80, 53, 0, reserved="reserved for 1 live master", unreserved_cap=6),
    ]
    selected = setup.launcher.select(setup.config, "slave", task)
    assert isinstance(selected, launch.Selection)
    assert (selected.hive, selected.account.name, selected.route_kind) == ("remote", account, placement.MASTER_LOGIN)
    assert selected.master_placement is None


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize(
    ("account", "rows"),
    [
        ("elsewhere", []),
        ("", []),
        ("current", [Account("claude", "current", "CLOSED", 0, 80, 1, 0)]),
    ],
    ids=["not-stored", "master-without-account", "at-the-master-floor"],
)
def test_a_slave_waits_with_the_reason_and_takes_no_other_account(
    setup: Any, account: str, rows: list[Account]
) -> None:
    task = slave_task(setup, account)
    write_hive(setup, excluded=[], ui="yes", master_logins=LOGINS)
    setup.herdr._quota_accounts = [Account("claude", "account", "room", 0, 80, 80, 6), *rows]
    waited = setup.launcher.select(setup.config, "slave", task)
    assert isinstance(waited, placement.Wait)
    assert waited.reason.startswith(placement.SLAVE_LOGIN_WAIT)
    assert (account or "no account") in waited.reason
    assert seat_spawn.room_refused(SpawnError(waited.reason, "unavailable"))
    assert placement_waits.read(setup.store, "fixture")["slave"]["lane"] == "slave"


@pytest.mark.feature("slave-on-master-login")
def test_a_placed_slave_carries_the_login_its_profile_and_the_checkout_of_its_hive(setup: Any) -> None:
    task = slave_task(setup, "current")
    setup.config = replace(setup.config, repo="/home/iamroot/dev/tcc-ecosystem/agentihooks")
    checkout = "/home/worker/dev/agentihooks"
    write_hive(setup, excluded=[], ui="yes", master_logins=LOGINS, repos=[checkout])
    selected = setup.launcher.select(setup.config, "slave", task)
    login = Account("claude", "current", "room", 0, None, None, kind=placement.MASTER_LOGIN)
    profile = setup.herdr._profile_decision.return_value
    assert (selected.account, selected.profile, selected.origin) == (login, profile, checkout)


@pytest.mark.feature("slave-on-master-login")
def test_a_slave_whose_assignment_names_no_harness_leaves_it_undecided() -> None:
    assert cast(Any, runtime)._login_harness("slave", {"launch_assignment": {"account": "of_master"}}) == ""


@pytest.mark.feature("slave-on-master-login")
def test_a_codex_slave_keeps_its_token_slot(setup: Any) -> None:
    task = {**slave_task(setup, ""), "launch_assignment": assigned("", "codex")}
    slots = [{"harness": "codex", "account": "business", "kind": "subscription"}]
    write_hive(setup, excluded=[], ui="yes", slots=slots, master_logins=LOGINS)
    setup.herdr._quota_accounts = [Account("codex", "business", "room", 0, 80, 80, 6)]
    selected = setup.launcher.select(setup.config, "slave", task)
    assert isinstance(selected, launch.Selection)
    assert (selected.account.name, selected.route_kind) == ("business", "subscription")


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize("model", ["opus", ""])
@pytest.mark.parametrize("route", [{}, {"route_kind": "master-login"}, {"route_kind": "subscription"}])
def test_a_slave_starts_on_the_slot_of_its_masters_login(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: dict[str, str], model: str
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: "other", 3: "of_master"})
    monkeypatch.setattr(master_claude_login, "drained", lambda account, now: not (account == "of_master" and now > 0))
    runner, config, seen = _runner(tmp_path, lambda *_: pytest.fail("a slave asked for a token account"), "slave")
    config.lanes = {}
    task: dict[str, Any] = {"id": "slave", "title": "proof", "seat": "slave@proof", **route}
    task["launch_assignment"] = {**assigned("of-master"), "model": model}
    placed = runner.spawn(config, "slave", "slave@a1b2c3-0002", task)
    assert _passed(seen[0])[:4] == ["--route", "claude-ai", "--slot", "3"]
    assert (placed.route_kind, placed.desired_route_kind) == ("interactive", None)


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize(("stored", "drained"), [({1: "other"}, False), ({}, False), ({1: "of_master"}, True)])
def test_a_slave_is_refused_where_its_masters_login_is_missing_or_drained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored: dict[int, str], drained: bool
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "logins", lambda: stored)
    monkeypatch.setattr(master_claude_login, "drained", lambda account, now: drained)
    runner, config, seen = _runner(tmp_path, lambda *_: ("claude", "requested"), "slave")
    task = {"id": "slave", "title": "proof", "seat": "slave@proof", "launch_assignment": assigned("of_master")}
    with pytest.raises(SpawnError, match=f"{placement.SLAVE_LOGIN_WAIT}: of_master") as refused:
        runner.spawn(config, "slave", "slave@a1b2c3-0002", task)
    assert refused.value.status == "unavailable"
    assert seen == []


def dead_slave(account: str) -> AgentRecord:
    return AgentRecord(
        "slave@a1b2c3-0002",
        "slave",
        "slave",
        harness="claude",
        profile="master",
        seat="slave@proof",
        account=account,
        conversation_id="c0ffee",
        state="dead",
    )


@pytest.mark.feature("slave-on-master-login")
def test_a_slave_resumes_on_the_slot_of_its_masters_login(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "logins", lambda: {2: "of_master"})
    monkeypatch.setattr(master_claude_login, "drained", lambda account, now: False)
    runner, config, agent, seen = _resuming(tmp_path, "c0ffee", "claude")
    config.slug = "proof"
    facts = {"lane": "slave", "task": "slave", "profile": "master", "seat": "slave@proof", "account": "of_master"}
    placed = runner.resume(config, replace(agent, name="slave@a1b2c3-0002", **facts), "resume")
    assert _passed(seen["runs"][0])[:4] == ["--route", "claude-ai", "--slot", "2"]
    assert placed.route_kind == "interactive"


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize(
    ("stored", "drained", "opens"), [("of_master", False, True), ("of_master", True, False), ("", False, False)]
)
def test_a_slave_reopens_only_while_its_login_is_stored_and_open(
    monkeypatch: pytest.MonkeyPatch, stored: str, drained: bool, opens: bool
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: stored} if stored else {})
    monkeypatch.setattr(master_claude_login, "drained", lambda account, now: drained)
    found = resume.blocker(dead_slave("of_master"), "/wt", lambda _: True, lambda *_: True)
    assert found == ("" if opens else placement.slave_wait("of_master"))


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize("saved", [None, {}])
def test_a_slave_with_no_assignment_waits_and_says_it_has_no_account(
    monkeypatch: pytest.MonkeyPatch, saved: dict[str, Any] | None
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: "", 2: "of_master"})
    monkeypatch.setattr(master_claude_login, "drained", lambda account, now: False)
    with pytest.raises(SpawnError, match=f"{placement.SLAVE_LOGIN_WAIT}: no account is closed"):
        slave_login.route("slave", "claude", saved)


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize(("account", "apart"), [("of-master", False), ("moved", True)])
def test_a_slave_does_not_reopen_on_an_account_its_master_left(account: str, apart: bool) -> None:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("proof", "/repo", max_eng=1, max_ci=1))
    lead = AgentRecord(
        "m-1", "master", "master", seat="master@proof", harness="claude", account=account, state="working"
    )
    store.put_agent("proof", lead)
    assert bool(slave_login.apart(store, "proof", dead_slave("of_master"))) is apart
    assert slave_login.apart(store, "proof", replace(dead_slave("x"), lane="eng")) == ""


@pytest.fixture
def left_behind(monkeypatch: pytest.MonkeyPatch) -> tuple[RedisStore, AgentRecord]:
    """A dead slave whose own login is still open while its live master runs on another account."""
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: "of_master"})
    monkeypatch.setattr(master_claude_login, "drained", lambda account, now: False)
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("proof", "/repo", max_eng=1, max_ci=1))
    lead = AgentRecord("m-1", "master", "master", seat="master@proof", harness="claude", account="moved")
    store.put_agent("proof", replace(lead, state="working"))
    slave = dead_slave("of_master")
    store.put_agent("proof", slave)
    store.seats.occupy("slave@proof", slave.name, 0)
    return store, slave


@pytest.mark.feature("slave-on-master-login")
def test_a_restore_keeps_a_slave_closed_whose_master_moved(
    tmp_path: Path, left_behind: tuple[RedisStore, AgentRecord]
) -> None:
    store, slave = left_behind
    reopening = RecoveringRuntime()
    outcomes = resume.reopen(store, "proof", {slave.name: str(tmp_path)}, reopening, 1_000, "the ledger")
    found = {outcome.name: (outcome.outcome, outcome.reason) for outcome in outcomes}
    assert found[slave.name] == (resume.AWAITING, "its master runs on moved, not on of_master")
    assert reopening.resumed == []


@pytest.mark.feature("slave-on-master-login")
def test_an_outage_never_resumes_a_slave_whose_master_moved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, left_behind: tuple[RedisStore, AgentRecord]
) -> None:
    from scripts.swarm import snapshot

    store, slave = left_behind
    reopening = RecoveringRuntime()
    monkeypatch.setattr(snapshot, "worktrees", lambda repo, names: {slave.name: str(tmp_path)})
    monkeypatch.setattr(resume, "_recovery_current", lambda *_: True)
    monkeypatch.setattr(resume, "_restart_from_handoff", lambda *_: "restarted from its handoff")
    context = resume.RestoreContext(reopening, 1_000, "the ledger")
    said = cast(Any, resume)._recover_process(store, "proof", slave, {}, context, "service is back")
    assert (said, reopening.resumed) == ("restarted from its handoff", [])


@pytest.mark.feature("slave-on-master-login")
def test_the_early_check_asks_for_the_login_of_the_live_master(setup: Any) -> None:
    task = {key: value for key, value in slave_task(setup, "").items() if key != "launch_assignment"}
    write_hive(setup, excluded=[], ui="yes", master_logins=LOGINS)
    waited = setup.launcher.select(setup.config, "slave", task)
    assert waited == placement.Wait(placement.slave_wait(""))
    lead = AgentRecord("m-1", "master", "master", seat="master@fixture", harness="claude", account="spare")
    setup.store.put_agent("fixture", replace(lead, state="working"))
    for asked in (task, {**task, "launch_assignment": assigned("current")}):
        selected = setup.launcher.select(setup.config, "slave", asked)
        assert (selected.account.name, selected.route_kind) == ("spare", placement.MASTER_LOGIN)


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize(
    ("account", "route", "said"),
    [
        ("of_master", "master-login", ""),
        ("of_master", "subscription", "token route subscription"),
        ("of_master", "", "token route unknown"),
        ("other", "interactive", "runs on"),
    ],
)
def test_the_live_check_names_a_slave_off_the_login_of_its_master(account: str, route: str, said: str) -> None:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("proof", "/repo", max_eng=1, max_ci=1))
    lead = AgentRecord("m-1", "master", "master", seat="master@proof", harness="claude", account="of_master")
    store.put_agent("proof", replace(lead, state="working"))
    store.put_agent("proof", replace(dead_slave(account), state="working", route_kind=route))
    found = slave_login.violations(store)
    assert len(found) == int(bool(said))
    assert said in "".join(found)


@pytest.mark.feature("slave-on-master-login")
@pytest.mark.parametrize(
    ("found", "said"),
    [([], "every Claude slave runs on the login of its master\n"), (["one", "two"], "one\ntwo\n")],
    ids=["clean", "two-off"],
)
def test_the_live_check_command_prints_what_it_found_and_fails_on_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], found: list[str], said: str
) -> None:
    store = RedisStore(StoreDouble())
    read = list[RedisStore]()
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    monkeypatch.setattr(slave_login, "violations", lambda given: read.append(given) or found)
    assert slave_login.main() == int(bool(found))
    assert capsys.readouterr().out == said
    assert read == [store]
