from typing import Any
from unittest.mock import patch

import pytest

from scripts.hive import agent_hives, auth, registry
from scripts.swarm.store import RedisStore
from tests.hive import member_login

SLUG = "alpha"
WORKER = "engineer@323133-0256"


@pytest.fixture
def client():
    from tests.store_double import StoreDouble

    return StoreDouble()


def test_issuing_a_token_never_reads_a_whole_member_map(client):
    grant = auth.mint(client, "laptop")

    with (
        patch.object(auth, "member", side_effect=AssertionError("read the member map")),
        patch.object(auth, "_legacy_member", side_effect=AssertionError("read the legacy member map")),
    ):
        token = auth.issue_agent(client, grant["id"], SLUG, WORKER)
        assert auth.agent_member(client, token, SLUG, WORKER) == grant["id"]


def test_a_minted_member_records_its_credential_digest_on_its_own(client):
    grant = auth.mint(client, "laptop")

    held = auth.hive_state.read(auth._store(client), f"holder.{grant['id']}")

    assert held == auth._digest(grant["ledger_credential"])


def test_a_member_minted_before_the_holder_record_still_issues_tokens(client):
    grant = auth.mint(client, "laptop")
    auth.hive_state.amend(auth._store(client), f"holder.{grant['id']}", lambda _: None)

    token = auth.issue_agent(client, grant["id"], SLUG, WORKER)

    assert auth.agent_member(client, token, SLUG, WORKER) == grant["id"]


def test_a_member_without_a_holder_record_is_refused_without_a_map_read_once_holders_are_enforced(client, monkeypatch):
    grant = auth.mint(client, "laptop")
    auth.hive_state.amend(auth._store(client), f"holder.{grant['id']}", lambda _: None)
    monkeypatch.setenv("AGENTIHOOKS_AUTH_LEGACY", "off")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_HOLDERS", "enforce")

    with patch.object(auth, "member", side_effect=AssertionError("read the member map")):
        with pytest.raises(auth.HiveError, match="^Hive membership was revoked$"):
            auth.issue_agent(client, grant["id"], SLUG, WORKER)


def test_revoking_a_member_drops_its_holder_record_and_refuses_issue(client):
    grant = auth.mint(client, "laptop")

    auth.revoke(client, grant["id"])

    assert auth.hive_state.read(auth._store(client), f"holder.{grant['id']}") is None
    with pytest.raises(auth.HiveError, match="^Hive membership was revoked$"):
        auth.issue_agent(client, grant["id"], SLUG, WORKER)


def test_an_unknown_member_is_refused_issue(client):
    with pytest.raises(auth.HiveError, match="^Hive membership was revoked$"):
        auth.issue_agent(client, "0123456789abcdef", SLUG, WORKER)


def test_a_failed_mint_forgets_the_holder_record(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    member_login.refuse_index_once(monkeypatch, "refused")
    with patch.object(auth.secrets, "token_hex", return_value="0123456789abcdef"), pytest.raises(auth.HiveError):
        auth.mint(client, "laptop")

    assert auth.hive_state.read(auth._store(client), "holder.0123456789abcdef") is None


@pytest.mark.parametrize("legacy", ["on", "off"])
def test_a_token_held_only_in_the_member_map_is_refused_without_reading_the_map(client, monkeypatch, legacy):
    grant = auth.mint(client, "laptop")
    unknown = f"hive.{grant['id']}.unknown"
    mapped = {"name": "laptop", "ledger": auth._digest(grant["ledger_credential"]), "agents": {}}
    mapped["agents"][auth._digest(unknown)] = [SLUG, WORKER]
    auth.hive_state.amend(auth._store(client), f"member.{grant['id']}", lambda _: mapped)
    monkeypatch.setenv("AGENTIHOOKS_AUTH_LEGACY", legacy)

    with patch.object(auth, "member", side_effect=AssertionError("read the member map")):
        assert auth.agent_member(client, unknown, SLUG, WORKER) is None


def test_a_token_held_only_in_a_per_token_record_is_refused(client):
    grant = auth.mint(client, "laptop")
    token = f"hive.{grant['id']}.old"
    digest = auth._digest(grant["ledger_credential"])
    record = {"ledger": digest, "scope": [SLUG, WORKER]}
    auth.hive_state.amend(auth._store(client), f"agent.{grant['id']}.{auth._digest(token)}", lambda _: record)

    assert auth.agent_member(client, token, SLUG, WORKER) is None


HOSTS_SWITCH = "AGENTIHOOKS_HIVE_MASTER_HOSTS"
MASTERS = ("master@323133-0301", "slave@323133-0302", "master-2@323133-0303", "slave-2@323133-0304")


def _placed(client: Any, member_id: str, *names: str) -> RedisStore:
    """A store in which the member opened its own record to masters and holds the placement of every name."""
    registry.update(client, member_id, ["excluded=", f"master-swarms={SLUG}", "capabilities=master"])
    store = RedisStore(client)
    placements = dict.fromkeys(names, member_id)
    auth.hive_state.amend(auth._store(client), f"placements.{SLUG}", lambda _: placements)
    return store


@pytest.mark.feature("hive-master-hosts")
@pytest.mark.parametrize("name", MASTERS)
def test_enforced_a_worker_member_holding_a_masters_placement_is_refused_its_token(
    client: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(HOSTS_SWITCH, "enforce")
    worker = auth.mint(client, "worker")["id"]
    store = _placed(client, worker, name)

    assert agent_hives.holds(store, worker, SLUG, name) is False

    auth.settle_masters(client, {auth.MASTERS_ENV: worker})
    assert agent_hives.holds(store, worker, SLUG, name) is True


@pytest.mark.feature("hive-master-hosts")
def test_until_enforced_a_worker_member_keeps_its_masters_token_and_is_logged_once_for_each_master(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(HOSTS_SWITCH, raising=False)
    worker = auth.mint(client, "worker")["id"]
    store = _placed(client, worker, *MASTERS[:2])

    assert [agent_hives.holds(store, worker, SLUG, name) for name in MASTERS[:2] for _ in range(2)] == [True] * 4
    assert capsys.readouterr().err == "".join(
        f"hive master host: {worker} runs {name} in {SLUG} and is not in masterMembers; "
        f"{HOSTS_SWITCH}=enforce refuses it\n"
        for name in MASTERS[:2]
    )


@pytest.mark.feature("hive-master-hosts")
def test_enforced_a_refused_master_prints_one_line(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(HOSTS_SWITCH, "enforce")
    worker = auth.mint(client, "worker")["id"]
    store = _placed(client, worker, MASTERS[0])

    assert [agent_hives.holds(store, worker, SLUG, MASTERS[0]) for _ in range(2)] == [False, False]
    assert capsys.readouterr().err == (
        f"hive master host: {worker} runs {MASTERS[0]} in {SLUG} and is not in masterMembers; refused\n"
    )


@pytest.mark.feature("hive-master-hosts")
def test_enforced_a_worker_token_never_reads_the_master_members(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(HOSTS_SWITCH, "enforce")
    worker = auth.mint(client, "worker")["id"]
    store = _placed(client, worker, WORKER)

    with patch.object(auth, "masters", side_effect=AssertionError("read the master members")):
        assert agent_hives.holds(store, worker, SLUG, WORKER) is True
    assert capsys.readouterr().err == ""


@pytest.mark.feature("hive-master-hosts")
def test_enforced_a_master_placed_on_another_hive_is_told_by_its_placement_alone(
    client: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv(HOSTS_SWITCH, "enforce")
    owner, worker = (auth.mint(client, name)["id"] for name in ("owner", "worker"))
    store = _placed(client, owner, MASTERS[0])

    assert agent_hives.holds(store, worker, SLUG, MASTERS[0]) is False
    assert capsys.readouterr().err == (
        f"hive agent token: refused {worker} the token of {MASTERS[0]} in {SLUG}, its placement names {owner}\n"
    )
