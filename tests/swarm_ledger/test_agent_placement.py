"""Hive agent token issue reads a placement the hub, the controller or the ledger wrote, never only the agent's row."""

import importlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, replace
from fnmatch import fnmatchcase
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

import pytest

from scripts.events.bus import StateConflict
from scripts.feature_checks import refused_agent_token
from scripts.hive import auth, hive_state
from scripts.swarm import fresh_proof
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from scripts.swarm_ledger import ledger_authority as authority
from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.api.errors import APIError
from tests.hive import test_controller_launch
from tests.hub import test_admission
from tests.swarm_ledger.api_fakes import as_services

controller = test_controller_launch.setup
hub = test_admission.rig

OWNER = "member-owner"
FORGER = "member-forger"
REFUSED = "Agent is not placed on this member's hive"
SLUG = "sw"
WORKER = "engineer@a1b2c3-0001"
SECOND = "engineer@a1b2c3-0003"
MASTER = "master@a1b2c3-0002"
MALFORMED = (f"hive.{OWNER}.probe-token", f"{WORKER}\r\n forged line")
SWITCH = "AGENTIHOOKS_HIVE_PLACEMENTS"


def placements() -> Any:
    return importlib.import_module("scripts.hive.agent_hives")


@contextmanager
def ledger_reads(store: RedisStore) -> Iterator[None]:
    with patch("scripts.swarm.store.redis_client", return_value=store.redis):
        yield


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[RedisStore]:
    from tests.store_double import StoreDouble

    monkeypatch.delenv(SWITCH, raising=False)
    placements().logged.cache_clear()
    placements().unsaid.cache_clear()
    held = RedisStore(StoreDouble())
    held.names.adopt(SLUG, "a1b2c3", "", "")
    for name in (WORKER, SECOND, MASTER):
        row = {"swarm": SLUG, "code": "a1b2c3", "retired_at": 0}
        held.redis.hset(held.names.key("name", name), mapping=row)
    with ledger_reads(held):
        yield held


def ask_token(member: str, slug: str, name: str) -> str:
    """The token the ledger route answers this member for this agent."""
    server = SimpleNamespace(
        authority=SimpleNamespace(
            hive_member=lambda credential: credential,
            hive_agent=authority.hive_agent,
            hive_agent_token=lambda member, slug, name: f"{member} {slug} {name}",
        )
    )
    headers = {"X-Hive-Credential": member, "X-Ledger-Agent": name}
    return routes.agent_token(SimpleNamespace(headers=headers), as_services(server), slug)["data"]["token"]


def rewrite(store: RedisStore, slug: str, name: str, hive: str) -> None:
    """What a member's own login may write: the agent's row, naming another hive."""
    [agent] = [each for each in store.agents(slug) if each.name == name]
    store.put_agent(slug, replace(agent, hive=hive))
    [written] = [each for each in store.agents(slug) if each.name == name]
    assert written.hive == hive


def run(store: RedisStore, name: str, hive: str, lane: str = "eng", seat: str = "eng-1@sw") -> None:
    store.start_execution(SLUG, AgentRecord(name, lane, "t1", seat=seat, hive=hive))


def run_master(store: RedisStore, hive: str) -> None:
    run(store, MASTER, hive, "master", "master@sw")


def make_master_members(store: RedisStore, *members: str) -> None:
    hive_state.amend(hive_state.credentials(store.redis, auth.PREFIX), auth.MASTERS, lambda _: list(members))


@pytest.mark.feature("hive-agent-token-placement")
def test_a_member_that_rewrites_an_agent_the_hub_placed_elsewhere_gets_no_token(hub: Any) -> None:
    name = hub.admitter.admit(SLUG, test_admission.ask(hive=OWNER))["name"]
    with ledger_reads(hub.store):
        assert ask_token(OWNER, SLUG, name) == f"{OWNER} {SLUG} {name}"
        rewrite(hub.store, SLUG, name, FORGER)
        with pytest.raises(APIError) as refused:
            ask_token(FORGER, SLUG, name)
        assert (refused.value.status, str(refused.value)) == (403, REFUSED)


@pytest.mark.feature("hive-agent-token-placement")
def test_a_member_that_rewrites_an_agent_the_controller_placed_elsewhere_gets_no_token(controller: Any) -> None:
    request = test_controller_launch.request_for(controller)
    selected = controller.launcher.select(controller.config, "eng", {"id": "task"})
    controller.launcher.admit(request, selected)
    with ledger_reads(controller.store):
        assert ask_token("remote", "fixture", request.name) == f"remote fixture {request.name}"
        rewrite(controller.store, "fixture", request.name, FORGER)
        with pytest.raises(APIError) as refused:
            ask_token(FORGER, "fixture", request.name)
        assert (refused.value.status, str(refused.value)) == (403, REFUSED)


@pytest.mark.feature("hive-agent-token-placement")
def test_a_token_is_refused_at_use_once_its_agent_is_placed_on_another_hive(store: RedisStore) -> None:
    run(store, WORKER, OWNER)
    placements().place(store, SLUG, WORKER, OWNER)
    with patch.object(authority, "hive_token_member", return_value=OWNER):
        assert authority.hive_principal(SLUG, "hive.token", WORKER) == WORKER
        placements().place(store, SLUG, WORKER, FORGER)
        assert authority.hive_principal(SLUG, "hive.token", WORKER) is None


@pytest.mark.feature("hive-agent-token-placement")
def test_an_agent_with_no_placement_is_logged_once_and_allowed_until_enforced(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    run(store, WORKER, OWNER)
    assert [authority.hive_agent(OWNER, SLUG, WORKER) for _ in range(2)] == [True, True]
    assert capsys.readouterr().err == (
        f"hive agent token: no placement names the hive of {WORKER} in {SLUG}, only its agent record names "
        f"{OWNER}; AGENTIHOOKS_HIVE_PLACEMENTS=enforce refuses it\n"
    )
    monkeypatch.setenv(SWITCH, "enforce")
    assert authority.hive_agent(OWNER, SLUG, WORKER) is False
    placements().place(store, SLUG, WORKER, OWNER)
    assert authority.hive_agent(OWNER, SLUG, WORKER) is True


@pytest.mark.feature("hive-agent-token-placement")
def test_enforced_a_self_started_master_belongs_to_the_master_member_that_first_got_its_token(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SWITCH, "enforce")
    make_master_members(store, OWNER, FORGER)
    run_master(store, OWNER)
    assert authority.hive_agent(OWNER, SLUG, MASTER) is True
    with patch.object(auth, "issue_agent", return_value="issued"):
        assert authority.hive_agent_token(OWNER, SLUG, MASTER) == "issued"
    assert placements().hive_of(store, SLUG, MASTER) == OWNER
    rewrite(store, SLUG, MASTER, FORGER)
    assert authority.hive_agent(FORGER, SLUG, MASTER) is False


@pytest.mark.feature("hive-agent-token-placement")
def test_enforced_an_unplaced_master_needs_a_master_member_and_an_unplaced_worker_is_refused(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(SWITCH, "enforce")
    make_master_members(store, OWNER)
    run_master(store, FORGER)
    run(store, WORKER, OWNER)
    assert authority.hive_agent(FORGER, SLUG, MASTER) is False
    assert authority.hive_agent(OWNER, SLUG, WORKER) is False


def listed_by_member(store: RedisStore, name: str) -> None:
    """An agent row the member's own login wrote, under a name no launch takes."""
    row = json.dumps(asdict(AgentRecord(name, "eng", "t1", hive=OWNER)))
    store.redis.hset(store.key(SLUG, "agents"), name, row)


def refused_twice(member: str, name: str) -> None:
    for _ in range(2):
        with pytest.raises(APIError) as refused:
            ask_token(member, SLUG, name)
        assert (refused.value.status, str(refused.value)) == (403, REFUSED)


@pytest.mark.feature("hive-agent-token-placement")
def test_enforced_a_token_refused_for_a_missing_placement_prints_one_line(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(SWITCH, "enforce")
    run(store, WORKER, OWNER)
    run(store, SECOND, OWNER, seat="eng-2@sw")
    refused_twice(OWNER, WORKER)
    refused_twice(OWNER, SECOND)
    placements().place(store, SLUG, WORKER, FORGER)
    refused_twice(OWNER, WORKER)
    assert capsys.readouterr().err == "".join(
        f"hive agent token: refused {OWNER} the token of {name} in {SLUG}, no placement names its hive\n"
        for name in (WORKER, SECOND)
    )


@pytest.mark.feature("hive-agent-token-placement")
@pytest.mark.parametrize("setting", ["", "enforce"])
def test_a_token_refused_for_a_placement_on_another_hive_prints_one_line_with_that_hive(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], setting: str
) -> None:
    monkeypatch.setenv(SWITCH, setting)
    run(store, WORKER, OWNER)
    placements().place(store, SLUG, WORKER, OWNER)
    assert ask_token(OWNER, SLUG, WORKER) == f"{OWNER} {SLUG} {WORKER}"
    assert capsys.readouterr().err == ""
    rewrite(store, SLUG, WORKER, FORGER)
    refused_twice(FORGER, WORKER)
    line = f"hive agent token: refused {FORGER} the token of {WORKER} in {SLUG}, its placement names {OWNER}\n"
    assert capsys.readouterr().err == line


@pytest.mark.feature("hive-agent-token-placement")
def test_a_refusal_never_prints_a_name_that_is_no_agent_name(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(SWITCH, "enforce")
    for name in MALFORMED:
        listed_by_member(store, name)
        refused_twice(OWNER, name)
    assert capsys.readouterr().err == (
        f"hive agent token: refused {OWNER} the token of an agent with a malformed name in {SLUG}, "
        "no placement names its hive\n"
    )


@pytest.mark.feature("hive-agent-token-placement")
def test_the_line_for_an_allowed_agent_never_prints_a_name_that_is_no_agent_name(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in MALFORMED:
        listed_by_member(store, name)
        assert ask_token(OWNER, SLUG, name) == f"{OWNER} {SLUG} {name}"
    assert capsys.readouterr().err == (
        f"hive agent token: no placement names the hive of an agent with a malformed name in {SLUG}, only its agent "
        f"record names {OWNER}; AGENTIHOOKS_HIVE_PLACEMENTS=enforce refuses it\n"
    )


@pytest.mark.feature("hive-agent-token-placement")
def test_the_live_check_fails_once_a_refusal_is_silent(monkeypatch: pytest.MonkeyPatch) -> None:
    check = refused_agent_token.told
    assert fresh_proof.CHECKS["refused-agent-token-line"] is check
    assert [check() for _ in range(2)] == [True, True]
    monkeypatch.setattr(placements(), "refused", Mock())
    assert check() is False


@pytest.mark.feature("hive-agent-token-placement")
def test_issue_records_no_placement_for_a_worker_and_keeps_the_one_a_master_has(store: RedisStore) -> None:
    make_master_members(store, OWNER)
    run(store, WORKER, OWNER)
    run_master(store, OWNER)
    placements().place(store, SLUG, MASTER, FORGER)
    with patch.object(auth, "issue_agent", return_value="issued"):
        authority.hive_agent_token(OWNER, SLUG, WORKER)
        authority.hive_agent_token(OWNER, SLUG, MASTER)
    assert placements().hive_of(store, SLUG, WORKER) is None
    assert placements().hive_of(store, SLUG, MASTER) == FORGER


@pytest.mark.feature("hive-agent-token-placement")
def test_a_placement_drops_the_names_the_swarm_no_longer_lists(store: RedisStore) -> None:
    run(store, WORKER, OWNER)
    placements().place(store, SLUG, WORKER, OWNER)
    run(store, SECOND, FORGER, seat="eng-2@sw")
    placements().place(store, SLUG, SECOND, FORGER)
    assert [placements().hive_of(store, SLUG, name) for name in (WORKER, SECOND)] == [OWNER, FORGER]
    store.drop_agent(SLUG, WORKER)
    placements().place(store, SLUG, SECOND, OWNER)
    assert [placements().hive_of(store, SLUG, name) for name in (WORKER, SECOND)] == [None, OWNER]


@pytest.mark.feature("hive-agent-token-placement")
def test_no_member_login_reads_or_writes_the_placement_record(store: RedisStore) -> None:
    before = set(store.redis.keys("*"))
    placements().place(store, SLUG, WORKER, OWNER)
    written = set(store.redis.keys("*")) - before
    assert written
    granted = (*auth.writable_keys(OWNER, master=True), f"{auth.ROOT}:*")
    assert [(key, pattern) for key in written for pattern in granted if fnmatchcase(key, pattern)] == []


@pytest.mark.feature("hive-agent-token-placement")
def test_a_failed_placement_write_stops_a_launch_only_once_enforced(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lost = f"the placement of {WORKER} in {SLUG} on {OWNER} was not recorded: kept changing"
    with patch.object(hive_state, "amend", side_effect=StateConflict("kept changing")):
        placements().place(store, SLUG, WORKER, OWNER)
        assert capsys.readouterr().err == f"hive agent token: {lost}\n"
        monkeypatch.setenv(SWITCH, "enforce")
        with pytest.raises(auth.HiveError, match=f"^{lost}$"):
            placements().place(store, SLUG, WORKER, OWNER)


@pytest.mark.feature("hive-agent-token-placement")
def test_a_controller_launch_whose_placement_is_refused_ends_its_execution(
    controller: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = test_controller_launch.request_for(controller)
    selected = controller.launcher.select(controller.config, "eng", {"id": "task"})
    monkeypatch.setattr(placements(), "place", Mock(side_effect=auth.HiveError("not recorded")))
    with pytest.raises(SwarmError, match="^not recorded$"):
        controller.launcher.admit(request, selected)
    [ended] = controller.store.executions("fixture", request.task["seat"])
    assert (ended.name, ended.state) == (request.name, "ended")
