from typing import Any
from unittest.mock import patch

import pytest

from scripts.hive import auth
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
