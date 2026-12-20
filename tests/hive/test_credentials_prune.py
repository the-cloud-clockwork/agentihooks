"""The prune of the Redis hive credential store removes dead records only, and service records stop piling up."""

import argparse
import re
import time
from typing import Any
from unittest.mock import patch

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth, cli, hive_state

pytestmark = pytest.mark.unit

SLUG = "alpha"
WORKER = "engineer@323133-1628"
PUBLIC = "redis://hive.example:6380/2"
THREE = "m3"
THREE_LEDGER = "ledger-three"
CURRENT = f"{auth.PREFIX}:state:credentials:current"


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> Any:
    import fakeredis

    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


def _write(client: Any, key: str, value: object) -> None:
    hive_state.amend(auth._store(client), key, lambda _: value)


def _seeded(client: Any) -> dict[str, Any]:
    live = auth.mint(client, "live", PUBLIC)
    token = auth.issue_agent(client, live["id"], SLUG, WORKER)
    held = auth._digest(live["ledger_credential"])
    member = hive_state.read(auth._store(client), f"member.{live['id']}")
    _write(client, f"member.{live['id']}", {**member, "agents": {"a": [SLUG, "old@1"], "b": [SLUG, "old@2"]}})
    _write(client, f"agent.{live['id']}.{auth._digest('hive.old')}", {"ledger": held, "scope": [SLUG, "old@1"]})
    gone = auth.mint(client, "gone", PUBLIC)
    auth.issue_agent(client, gone["id"], SLUG, WORKER)
    auth.revoke(client, gone["id"])
    client.set(f"{auth.PREFIX}:ledger:{auth._digest(gone['ledger_credential'])}", gone["id"])
    three = auth._digest(THREE_LEDGER)
    client.set(f"{auth.PREFIX}:ledger:{three}", THREE)
    client.hset(f"{auth.PREFIX}:member:{THREE}", "agent:x", '["alpha", "old@3"]')
    _write(client, f"member.{THREE}", {"name": "three", "ledger": three, "agents": {}})
    _write(client, f"holder.{THREE}", three)
    three_token = auth.issue_agent(client, THREE, SLUG, WORKER)
    service = auth.issue_service(client, "hub-live")
    _write(client, f"service.{auth._digest('hub-dead')}", {"digest": "x", "expires": time.time() - 1})
    _write(client, f"service.{auth._digest('hub-stray')}", {"digest": "x", "expires": time.time() + 300})
    return {"live": live, "token": token, "three_token": three_token, "service": service, "gone": gone}


def _lines(verb: str, counts: tuple[int, ...], entries: int, kept: int = 0) -> list[str]:
    return [
        f"{verb}strip the agents map of {counts[0]} member records ({entries} entries)",
        f"{verb}remove {counts[1]} per-token agent records",
        f"{verb}remove {counts[2]} agent records whose ledger credential maps to no member of theirs",
        f"{verb}remove {counts[3]} expired service records",
        f"{verb}write {counts[4]} ledger mappings held only in legacy keys",
        f"{verb}index {counts[5]} live service records",
        f"kept {kept} records that changed during the run",
    ]


@pytest.mark.feature("hive-credentials-prune")
def test_the_dry_run_counts_every_dead_record_and_changes_nothing(client: Any) -> None:
    _seeded(client)
    before, revision = client.hgetall(CURRENT), client.get(f"{auth.PREFIX}:state:credentials:revision")

    out = auth.prune_credentials(client, apply=False)

    assert out.splitlines()[:-1] == _lines("would ", (1, 1, 1, 1, 1, 1), 2)
    assert out.splitlines()[-1] == f"store revision {revision} -> {revision}"
    assert client.hgetall(CURRENT) == before
    assert not re.search(r"[0-9a-f]{16}", out)


@pytest.mark.feature("hive-credentials-prune")
def test_the_apply_removes_only_dead_records_and_keeps_every_live_one_byte_identical(client: Any) -> None:
    seeded = _seeded(client)
    live = seeded["live"]["id"]
    kept = [
        auth._agent_key(live, SLUG, WORKER),
        auth._agent_key(THREE, SLUG, WORKER),
        f"service.{auth._digest('hub-live')}",
        f"holder.{live}",
        f"ledger.{auth._digest(seeded['live']['ledger_credential'])}",
    ]
    before = {key: client.hget(CURRENT, key) for key in kept}
    legacy = {key: client.get(key) for key in client.keys(f"{auth.PREFIX}:ledger:*")}

    out = auth.prune_credentials(client, apply=True)

    assert out.splitlines()[:-1] == _lines("", (1, 1, 1, 1, 1, 1), 2)
    assert {key: client.hget(CURRENT, key) for key in kept} == before
    stripped = auth.member(client, live)
    assert stripped is not None and stripped["agents"] == {}
    gone = seeded["gone"]["id"]
    assert not [key for key in client.hkeys(CURRENT) if key.startswith(f"agent.{gone}.")]
    assert not client.hexists(CURRENT, f"agent.{live}.{auth._digest('hive.old')}")
    assert not client.hexists(CURRENT, f"service.{auth._digest('hub-dead')}")
    assert not client.exists(f"{auth.PREFIX}:state:credentials:history:service.{auth._digest('hub-dead')}")
    assert hive_state.read(auth._store(client), f"ledger.{auth._digest(THREE_LEDGER)}") == THREE
    indexed = sorted(f"service.{auth._digest(holder)}" for holder in ("hub-live", "hub-stray"))
    assert hive_state.read(auth._store(client), auth.SERVICES) == indexed
    assert hive_state.read(auth._store(client), f"ledger.{auth._digest(seeded['gone']['ledger_credential'])}") is None
    assert {key: client.get(key) for key in client.keys(f"{auth.PREFIX}:ledger:*")} == legacy
    assert client.hget(f"{auth.PREFIX}:member:{THREE}", "agent:x") == '["alpha", "old@3"]'
    assert not re.search(r"[0-9a-f]{16}", out)


@pytest.mark.feature("hive-credentials-prune")
def test_after_the_apply_live_members_still_issue_check_refresh_and_services_still_pass(client: Any) -> None:
    seeded = _seeded(client)
    live = seeded["live"]

    auth.prune_credentials(client, apply=True)

    assert auth.agent_member(client, seeded["token"], SLUG, WORKER) == live["id"]
    assert auth.agent_member(client, seeded["three_token"], SLUG, WORKER) == THREE
    fresh = auth.issue_agent(client, THREE, SLUG, "engineer@2")
    assert auth.agent_member(client, fresh, SLUG, "engineer@2") == THREE
    assert auth.refresh(client, live["ledger_credential"], PUBLIC)["id"] == live["id"]
    assert auth.refresh(client, THREE_LEDGER, PUBLIC)["id"] == THREE
    assert auth.controller(client, seeded["service"])
    with pytest.raises(auth.HiveError, match="^Hive membership was revoked$"):
        auth.issue_agent(client, seeded["gone"]["id"], SLUG, WORKER)


@pytest.mark.feature("hive-credentials-prune")
def test_a_rerun_removes_nothing(client: Any) -> None:
    _seeded(client)
    auth.prune_credentials(client, apply=True)

    assert auth.prune_credentials(client, apply=True).splitlines()[:-1] == _lines("", (0, 0, 0, 0, 0, 0), 0)


@pytest.mark.feature("hive-credentials-prune")
def test_a_record_renewed_after_the_scan_is_kept_and_counted(client: Any) -> None:
    _seeded(client)
    dead = f"service.{auth._digest('hub-dead')}"
    planned = auth._planned

    def renewed(*args: Any) -> Any:
        plan = planned(*args)
        _write(client, dead, {"digest": "x", "expires": time.time() + 300})
        return plan

    with patch.object(auth, "_planned", renewed):
        out = auth.prune_credentials(client, apply=True)

    assert out.splitlines()[:-1] == _lines("", (1, 1, 1, 0, 1, 2), 2, kept=1)
    assert hive_state.read(auth._store(client), dead)["expires"] > time.time()


@pytest.mark.feature("hive-credentials-prune")
def test_the_prune_refuses_a_credential_store_off_redis(client: Any) -> None:
    with (
        patch.object(auth, "_store", return_value=object()),
        pytest.raises(auth.HiveError, match="^prune-credentials runs only while the hive credentials are on Redis$"),
    ):
        auth.prune_credentials(client, apply=True)


@pytest.mark.feature("hive-credentials-prune")
def test_issuing_a_service_credential_removes_the_expired_records_its_index_lists(client: Any) -> None:
    kept = auth.issue_service(client, "hub-old")
    auth.issue_controller(client)
    auth.issue_service(client, "hub-dead")
    auth.issue_service(client, "controller-dead")
    for holder in ("hub-dead", "controller-dead", "hub-unlisted"):
        _write(client, f"service.{auth._digest(holder)}", {"digest": "x", "expires": time.time() - 1})

    issued = auth.issue_service(client, "hub-new")

    services = sorted(key for key in client.hkeys(CURRENT) if key.startswith("service."))
    assert services == sorted(f"service.{auth._digest(holder)}" for holder in ("hub-old", "hub-new", "hub-unlisted"))
    listed = sorted(f"service.{auth._digest(holder)}" for holder in ("hub-old", "hub-new"))
    assert hive_state.read(auth._store(client), auth.SERVICES) == listed
    assert not client.exists(f"{auth.PREFIX}:state:credentials:history:service.{auth._digest('hub-dead')}")
    assert auth.controller(client, kept)
    assert auth.controller(client, issued)
    assert client.hexists(CURRENT, "controller")


@pytest.mark.feature("hive-credentials-prune")
def test_a_service_record_renewed_during_the_sweep_is_kept_and_stays_indexed(client: Any) -> None:
    auth.issue_service(client, "hub-dead")
    dead = f"service.{auth._digest('hub-dead')}"
    _write(client, dead, {"digest": "x", "expires": time.time() - 1})
    store = auth._store(client)
    delete = RedisStateStore.delete

    def renewed(self: RedisStateStore, key: str, revision: int) -> int:
        _write(client, key, {"digest": "x", "expires": time.time() + 300})
        return delete(self, key, revision)

    with patch.object(RedisStateStore, "delete", renewed):
        auth.issue_service(client, "hub-new")

    assert hive_state.read(store, dead)["expires"] > time.time()
    assert dead in hive_state.read(store, auth.SERVICES)


@pytest.mark.feature("hive-credentials-prune")
def test_the_first_service_credential_creates_the_service_index(client: Any) -> None:
    assert hive_state.read(auth._store(client), auth.SERVICES) is None

    auth.issue_service(client, "hub-first")

    assert hive_state.read(auth._store(client), auth.SERVICES) == [f"service.{auth._digest('hub-first')}"]


@pytest.mark.feature("hive-credentials-prune")
def test_replicas_issuing_and_renewing_concurrently_keep_every_record_and_index_entry(client: Any) -> None:
    first = auth.issue_service(client, "hub-a")
    amend = hive_state.amend
    raced: list[str] = []

    def concurrent(store: Any, key: str, change: Any, *args: Any) -> Any:
        if key == auth.SERVICES and not raced:
            raced.append(key)
            auth.keep_service(client, first)
            auth.issue_service(client, "hub-c")
        return amend(store, key, change, *args)

    with patch.object(hive_state, "amend", concurrent):
        auth.issue_service(client, "hub-b")

    keys = sorted(f"service.{auth._digest(holder)}" for holder in ("hub-a", "hub-b", "hub-c"))
    assert raced == [auth.SERVICES]
    assert sorted(key for key in client.hkeys(CURRENT) if key.startswith("service.")) == keys
    assert hive_state.read(auth._store(client), auth.SERVICES) == keys
    assert auth.controller(client, first)


@pytest.mark.feature("hive-credentials-prune")
def test_the_hive_prune_command_counts_by_default_and_removes_only_with_apply(
    client: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    _seeded(client)

    with patch.object(cli, "redis_client", return_value=client):
        assert cli.main(["prune-credentials"]) == 0
        assert cli.main(["prune-credentials", "--dry-run"]) == 0
        counted = client.hgetall(CURRENT)
        assert cli.main(["prune-credentials", "--apply"]) == 0

    out = capsys.readouterr().out.splitlines()
    assert out[:7] == out[8:15] == _lines("would ", (1, 1, 1, 1, 1, 1), 2)
    assert out[16:23] == _lines("", (1, 1, 1, 1, 1, 1), 2)
    assert len(counted) > len(client.hgetall(CURRENT))
    with pytest.raises(SystemExit):
        cli._parser().parse_args(["prune-credentials", "--dry-run", "--apply"])


@pytest.mark.feature("hive-credentials-prune")
def test_the_hive_help_names_the_prune_command() -> None:
    commands = next(action for action in cli._parser()._actions if isinstance(action, argparse._SubParsersAction))
    helps = {choice.dest: choice.help for choice in commands._choices_actions}

    assert helps["prune-credentials"] == (
        "Count, and with --apply remove, the dead records of the Redis hive credential store"
    )
