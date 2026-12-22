import logging
import os
from argparse import Namespace
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events import config, factory, nkey, state
from scripts.events.bus import PayloadTooLarge, StateRefused
from scripts.events.config import BusConfig
from scripts.hive import auth, both_stores, cli, daemon, hive_state, nats_grant, server
from tests.hive.test_nats_grant import PUBLIC, _signed
from tests.hive.test_nats_grant import admin as admin
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit

FLEET = ("metrics-interval", "fleet-checkpoint", "routing", "names", "operator-words", "hives")


def _allow(claims: dict[str, Any]) -> list[str]:
    return claims["pub"]["allow"]


def _kv(allow: list[str]) -> list[str]:
    return [subject for subject in allow if subject.startswith("$KV.") or ".KV_" in subject]


@pytest.mark.feature("fleet-state-buckets-root-kv")
@pytest.mark.parametrize("swarms", [None, ("rig",)])
def test_a_member_reads_every_fleet_bucket_and_writes_only_its_own_hive_record(swarms: tuple[str, ...] | None) -> None:
    allow = _allow(nats_grant.member_claims("member", swarms, member="m1"))

    for bucket in FLEET:
        assert {
            f"$JS.API.STREAM.INFO.KV_{bucket}",
            f"$JS.API.STREAM.MSG.GET.KV_{bucket}",
            f"$JS.API.CONSUMER.CREATE.KV_{bucket}",
        } <= set(allow)
    writes = [subject for subject in _kv(allow) if subject.startswith("$KV.") and "scheduler" not in subject]
    writes = [subject for subject in writes if swarms is None or subject.split(".")[1] != "swarm-records"]
    if swarms is None:
        writes = [subject for subject in writes if subject.split(".")[1] in FLEET]
    assert writes == ["$KV.hives.m1"]
    assert not [subject for subject in allow if "hive-credentials" in subject]


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_member_grant_holds_no_purge_or_chunk_subject_on_the_fleet_buckets() -> None:
    allow = _allow(nats_grant.member_claims("member", ("rig",), member="m1", master=True))

    assert not [subject for subject in allow if "PURGE" in subject or "_chunks" in subject]
    assert "$KV.operator-words.>" not in _allow(nats_grant.member_claims("member", ("rig",), member="m1"))


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_render_for_no_one_hive_carries_no_fleet_grant() -> None:
    assert not [subject for subject in _allow(nats_grant.member_claims("member")) if subject in _fleet_subjects()]


def _fleet_subjects() -> set[str]:
    return set(nats_grant.fleet_publish("*", master=True, state_admin=True))


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_master_member_writes_the_fleet_families_but_not_credentials() -> None:
    allow = set(_allow(nats_grant.member_claims("member", ("rig",), member="m1", master=True)))

    assert {f"$KV.{bucket}.>" for bucket in FLEET} <= allow
    assert not [subject for subject in allow if "hive-credentials" in subject]


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_state_admin_member_writes_every_fleet_bucket_with_credentials() -> None:
    allow = set(_allow(nats_grant.member_claims("member", ("rig",), member="root", state_admin=True)))

    assert {f"$KV.{bucket}.>" for bucket in state.FLEET_BUCKETS} <= allow
    assert "$JS.API.STREAM.MSG.GET.KV_hive-credentials" in allow


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_hive_join_claims_cover_only_its_buckets_and_may_page_the_two_of_the_hives() -> None:
    allow = _allow(nats_grant.hive_join_claims("user"))

    assert {subject.split(".")[1] for subject in allow if subject.startswith("$KV.")} == {
        "hives",
        "hive-credentials",
        "swarm-records",
        "swarm-login-records",
    }
    assert [subject for subject in allow if "PURGE" in subject] == [
        "$JS.API.STREAM.PURGE.KV_hives",
        "$JS.API.STREAM.PURGE.KV_hive-credentials",
    ]
    assert not [subject for subject in allow if "CREATE.KV" in subject and "CONSUMER" not in subject]


def _offline_signer() -> nats_grant.Signer:
    operator, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    return nats_grant.Signer(operator, account, "system", "nats://bus.example.test:4222", operator.public, {})


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_hive_join_binds_its_own_user_only_when_a_hive_bucket_is_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    signed = _offline_signer()
    for name in (config.BACKEND_ENV, config.URL_ENV, config.BIND_ENV, config.CREDENTIALS_ENV):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "routing")
    cli._open_hive_buckets(signed)
    assert config.BACKEND_ENV not in os.environ

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "routing,hives")
    cli._open_hive_buckets(signed)
    found = BusConfig.from_environ()
    assert (found.backend, found.url, found.provision) == ("nats", signed.url, False)
    _, user = nkey.parse_creds(found.credentials or "")
    assert user.public == nkey.derive(signed.account, nkey.USER, nats_grant.HIVE_JOIN_LABEL).public


@pytest.mark.feature("hive-both-stores")
def test_the_hive_endpoint_has_its_nats_settings_before_it_writes_the_master_list(
    admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in (config.BACKEND_ENV, config.URL_ENV, config.BIND_ENV, config.CREDENTIALS_ENV):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    monkeypatch.setenv(both_stores.BOTH_ENV, "hives,hive-credentials")
    seen: list[str | None] = []
    signed, served = _offline_signer(), SimpleNamespace(server_address=("", 1), serve_forever=lambda: None)
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli, "_signer", lambda: signed)
    monkeypatch.setattr(cli.auth, "settle_masters", lambda *_: seen.append(os.environ.get(config.BACKEND_ENV)))
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(cli.server, "make_server", lambda *_, **__: served)

    assert cli._serve(Namespace(tls_cert=None, tls_key=None, redis_url=PUBLIC, host="127.0.0.1", port=1)) == 0

    assert seen == ["nats"]


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_the_grant_handed_out_carries_the_state_bus_buckets(admin: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    member = auth.mint(admin, "h1", PUBLIC)
    signed = replace(_offline_signer(), member_swarms={member["id"]: ("rig",)})
    monkeypatch.delenv(state.BUS_BUCKETS_ENV, raising=False)
    assert "state_bus_buckets" not in server._grant("refresh", admin, member["ledger_credential"], PUBLIC, signed)

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    assert server._grant("refresh", admin, member["ledger_credential"], PUBLIC, None)["state_bus_buckets"] == ""
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "routing")
    grant = server._grant("refresh", admin, member["ledger_credential"], PUBLIC, signed)
    assert grant["state_bus_buckets"] == "routing"


@pytest.mark.feature("fleet-state-buckets-root-kv")
@pytest.mark.parametrize(("listed", "master", "admin_list"), [("", False, ""), ("m", True, ""), ("", False, "m")])
def test_a_refresh_mints_master_and_state_admin_grants_from_the_deployment(
    admin: Any, monkeypatch: pytest.MonkeyPatch, listed: str, master: bool, admin_list: str
) -> None:
    member = auth.mint(admin, "h1", PUBLIC)
    signed = replace(_offline_signer(), member_swarms={member["id"]: ("rig",)})
    auth.settle_masters(admin, {auth.MASTERS_ENV: member["id"] if listed else ""})
    monkeypatch.setenv(auth.STATE_ADMINS_ENV, member["id"] if admin_list else "")

    grant = server._grant("refresh", admin, member["ledger_credential"], PUBLIC, signed)

    allow = nkey.claims(nkey.parse_creds(grant["nats_credentials"])[0])["nats"]["pub"]["allow"]
    assert ("$KV.names.>" in allow) is (master or bool(admin_list))
    assert ("$KV.hive-credentials.>" in allow) is bool(admin_list)


@pytest.mark.feature("fleet-state-buckets-root-kv")
@pytest.mark.parametrize("listed", ["", "routing,hives"])
def test_the_env_file_keeps_the_state_bus_buckets_across_a_refresh(tmp_path: Any, listed: str) -> None:
    from dotenv import dotenv_values

    grant = {"id": "ab12", "ledger_credential": "led", "redis_url": "redis://h:1/0", "state_bus_buckets": listed}

    for _ in range(2):
        path = auth.write_env(tmp_path, "http://hive.example:8770", grant)
        assert dotenv_values(path)[state.BUS_BUCKETS_ENV] == listed
    del grant["state_bus_buckets"]
    assert state.BUS_BUCKETS_ENV not in dotenv_values(auth.write_env(tmp_path, "http://hive.example:8770", grant))


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_the_daemon_index_write_swallows_a_bus_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(*args: object) -> None:
        raise StateRefused('nats: permissions violation for publish to "$kv.hives._index"')

    monkeypatch.setattr(hive_state, "indexed", refused)

    daemon._index_hive(object(), "m1")  # pyright: ignore[reportArgumentType]


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_hive_records_and_credentials_pick_their_backend_per_bucket(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(state.BACKEND_ENV, raising=False)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "hives")

    assert not hive_state.on_redis(hive_state.RECORDS)
    assert hive_state.on_redis(hive_state.CREDENTIALS)
    assert not hive_state.on_redis()


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_routing_policy_names_a_bus_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import place

    def refused(environ: object) -> None:
        raise StateRefused('nats: permissions violation for publish to "$js.api.stream.info.kv_routing"')

    monkeypatch.setattr(place, "_client", refused)

    with pytest.raises(place.SettingsError, match="refused by the bus: nats: permissions violation"):
        place.policy("claude", {})


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_operator_words_logs_a_bus_refusal_and_falls_back(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from hooks.context import operator_words

    def refused(shared: object) -> None:
        raise StateRefused('nats: permissions violation for publish to "$kv.operator-words.names"')

    monkeypatch.setattr(operator_words, "_SHARED", [object()])
    monkeypatch.setattr(operator_words, "_REFUSED", [])

    with caplog.at_level(logging.WARNING, logger=operator_words.__name__):
        assert operator_words._shared_call(refused, "default") == "default"
        assert operator_words._shared_call(refused, "again") == "again"

    refusal = 'nats: permissions violation for publish to "$kv.operator-words.names"'
    assert [record.getMessage() for record in caplog.records] == [
        f"the bus refused the shared operator words store: {refusal}"
    ]


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_plain_member_skips_the_shared_operator_words_write_only_on_the_bus(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import operator_words

    account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)

    def creds(master: bool) -> str:
        claims = nats_grant.member_claims(user.public, ("rig",), member="m1", master=master)
        return nkey.creds(nkey.encode_jwt(account, user.public, "hive-m1", claims), user.seed)

    monkeypatch.delenv(state.BACKEND_ENV, raising=False)
    monkeypatch.setenv(config.CREDENTIALS_ENV, creds(master=False))
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "")
    assert operator_words._writes_shared()
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "operator-words")
    assert not operator_words._writes_shared()
    assert operator_words._mirror("rig", "master", 1, "words") is False
    monkeypatch.setenv(config.CREDENTIALS_ENV, creds(master=True))
    assert operator_words._writes_shared()


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    buses: list[Any] = []
    real = factory.open_bus

    def recorded(found: BusConfig) -> Any:
        bus = real(found)
        buses.append(bus)
        return bus

    state._root.cache_clear()
    monkeypatch.setattr(factory, "open_bus", recorded)
    yield buses
    state._root.cache_clear()
    for bus in buses:
        bus.close()


def _provisioned(signed: nats_grant.Signer, *buckets: str) -> None:
    from scripts.events import nats

    hub = nats.open_bus(
        BusConfig(
            backend="nats",
            url=signed.url,
            credentials=_signed(signed, "hub", nats_grant.controller_claims()),
            provision=True,
            scoped=True,
        )
    )
    try:
        for bucket in buckets:
            hub.state(bucket)
    finally:
        hub.close()


def _member_env(signed: nats_grant.Signer, member: str, listed: str) -> dict[str, str]:
    credentials = nats_grant.mint(replace(signed, member_swarms={member: ("rig",)}), member)
    return {
        config.BACKEND_ENV: "nats",
        config.URL_ENV: signed.url,
        config.CREDENTIALS_ENV: credentials,
        config.SCOPED_ENV: "1",
        config.BIND_ENV: "1",
        state.BUS_BUCKETS_ENV: listed,
    }


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_member_writes_its_own_hive_record_and_is_refused_on_another(signer: Any, opened: list[Any]) -> None:
    _provisioned(signer, "hives", "routing", "hive-credentials")
    environ = _member_env(signer, "m1", "hives,routing,hive-credentials")
    records = state.open_state("hives", environ)

    revision = records.create("m1", b'{"name": "m1"}')
    written = records.get("m1")
    assert written is not None
    assert written.value == b'{"name": "m1"}'
    with pytest.raises(StateRefused, match=r'permissions violation for publish to "\$kv\.hives\.h2"'):
        records.create("h2", b"{}")
    with pytest.raises(PayloadTooLarge, match="writes no pages"):
        records.update("m1", os.urandom(2 * 1024 * 1024), revision)

    routing = state.open_state("routing", environ)
    assert routing.get("claude-api-weight") is None
    with pytest.raises(StateRefused):
        routing.create("claude-api-weight", b"1")
    assert not issubclass(StateRefused, state.unavailable(environ))
    with pytest.raises(StateRefused, match="kv_hive-credentials"):
        state.open_state("hive-credentials", environ)


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_hive_join_pages_a_large_credential_record_through_its_own_user(signer: Any, opened: list[Any]) -> None:
    _provisioned(signer, "hives", "hive-credentials")
    environ = {**nats_grant.hive_join_env(signer), state.BUS_BUCKETS_ENV: "hives,hive-credentials"}
    store = state.open_state("hive-credentials", environ)
    large = os.urandom(2 * 1024 * 1024)

    revision = store.create("member.m1", large)
    store.update("member.m1", large[::-1], revision)

    paged = store.get("member.m1")
    assert paged is not None
    assert paged.value == large[::-1]
    assert state.open_state("hives", environ).create("_index", b'["m1"]')


def _root_allow(home: Any) -> list[str]:
    from scripts.hive import root_bus

    stored = nkey.parse_creds((home / root_bus.FOLDER / root_bus.CREDS_FILE).read_text())[0]
    return nkey.claims(stored)["nats"]["pub"]["allow"]


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_the_workstation_root_bus_is_a_state_admin_only_when_its_settings_name_root(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import root_bus

    signed = replace(_offline_signer(), member_swarms={"root": ("rig",)})
    monkeypatch.setenv(auth.STATE_ADMINS_ENV, "")
    root_bus.write(tmp_path, signed, "root")
    assert not root_bus.stale(tmp_path, signed, "root")
    assert "$KV.hive-credentials.>" not in _root_allow(tmp_path)

    monkeypatch.setenv(auth.STATE_ADMINS_ENV, "root")
    assert root_bus.stale(tmp_path, signed, "root")
    root_bus.write(tmp_path, signed, "root")
    assert not root_bus.stale(tmp_path, signed, "root")
    assert {"$KV.hive-credentials.>", "$KV.routing.>", "$KV.names.>"} <= set(_root_allow(tmp_path))
