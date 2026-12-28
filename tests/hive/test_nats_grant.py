import json
import socket
import threading
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import openbao_kv
from scripts.ci_hive_nats_grants import LEDGER_PUBLISH, overlaps
from scripts.events import nkey
from scripts.events.config import BusConfig
from scripts.hive import auth, nats_grant, remove, server
from tests.events import nats_server
from tests.hive.nats_answers import Answers
from tests.joined_server import joined

pytestmark = pytest.mark.unit

SYSTEM_LIMITS = {"subs": -1, "data": -1, "payload": -1, "imports": -1, "exports": -1, "conn": -1, "leaf": -1}


@pytest.fixture
def admin():
    from tests.store_double import StoreDouble

    return StoreDouble()


def _user_creds(account: nkey.KeyPair, name: str) -> str:
    user = nkey.create(nkey.USER)
    return nkey.creds(nkey.encode_jwt(account, user.public, name, nats_grant.user_claims()), user.seed)


def _unscoped(signer: nats_grant.Signer, member_id: str) -> str:
    """Sign the swarm wide member claims directly, since the hub mint refuses every signer without member swarms."""
    user = nats_grant.member_user(signer, member_id)
    claims = nats_grant.member_claims(user.public, None, member=member_id)
    return nkey.creds(nkey.encode_jwt(signer.account, user.public, f"hive-{member_id}", claims), user.seed)


@pytest.fixture
def signer(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[nats_grant.Signer]:
    operator, system, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT), nkey.create(nkey.ACCOUNT)
    claims = {"type": "operator", "version": 2, "system_account": system.public}
    system_jwt = nkey.encode_jwt(
        operator, system.public, "SYS", {"type": "account", "version": 2, "limits": SYSTEM_LIMITS}
    )
    config = tmp_path / "nats.conf"

    with nats_server.storage(tmp_path / "data") as data:

        def command(port: int) -> list[str]:
            config.write_text(
                f"host: 127.0.0.1\nport: {port}\nmax_control_line: {getattr(request, 'param', 65536)}\n"
                f"operator: {nkey.encode_jwt(operator, operator.public, 'op', claims)}\n"
                f"system_account: {system.public}\n"
                f'jetstream: {{store_dir: "{data / "js"}", max_file_store: {nats_server.STORE_LIMIT}}}\n'
                f'resolver: {{type: full, dir: "{data / "jwt"}"}}\n'
                f"resolver_preload: {{\n  {system.public}: {system_jwt}\n"
                f"  {account.public}: {nats_grant.account_jwt(operator, account, {})}\n}}\n"
            )
            return [nats_server.binary(), "-c", str(config)]

        with nats_server.on_free_port(command, tmp_path / "nats.log") as port:
            url = f"nats://127.0.0.1:{port}"
            yield nats_grant.Signer(operator, account, _user_creds(system, "sys"), url, operator.public)


def _opens(signer: nats_grant.Signer, credentials: str | None) -> bool:
    from scripts.events import nats

    try:
        bus = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=credentials, provision=False))
    except Exception as exc:
        assert "authorization" in str(exc).lower()
        return False
    bus.close()
    return True


def _refresh(admin, signer, ledger_credential: str) -> dict:
    httpd = joined(server.make_server(admin, "127.0.0.1", 0, signer=signer))
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    payload = json.dumps({"ledger_credential": ledger_credential}).encode()
    try:
        with socket.create_connection(("127.0.0.1", httpd.server_address[1]), timeout=5) as conn:
            conn.sendall(b"POST /hive/refresh HTTP/1.0\r\nContent-Length: %d\r\n\r\n%s" % (len(payload), payload))
            reply = b""
            while chunk := conn.recv(65536):
                reply += chunk
    finally:
        httpd.shutdown()
        httpd.server_close()
    return json.loads(reply.partition(b"\r\n\r\n")[2])


def test_the_server_refuses_a_bus_with_no_signed_credential(signer):
    assert not _opens(signer, None)


def test_hive_serve_mints_a_member_credential_the_bus_opens_with(admin, signer):
    member = auth.mint(admin, "h1")
    grant = _refresh(admin, replace(signer, member_swarms={member["id"]: ("rig",)}), member["ledger_credential"])
    jwt, user = nkey.parse_creds(grant["nats_credentials"])
    assert user == nats_grant.member_user(signer, member["id"])
    assert _opens(signer, grant["nats_credentials"])


def _violations(signer: nats_grant.Signer, credentials: str, act, refused: bool = False) -> list[str]:
    import asyncio

    import nats as nats_client

    from scripts.events.nats import auth_options

    async def run() -> list[str]:
        seen, violated = [], asyncio.Event()

        async def error_cb(exc):
            seen.append(str(exc))
            violated.set()

        nc = await nats_client.connect(
            signer.url, allow_reconnect=False, error_cb=error_cb, **auth_options(credentials)
        )
        try:
            await act(nc)
            await nc.flush()
            if refused:
                # nats-py writes the flush PING ahead of buffered commands, so the -ERR can follow its PONG.
                await asyncio.wait_for(violated.wait(), 5)
        finally:
            await nc.close()
        return seen

    return asyncio.run(run())


def test_a_member_credential_cannot_publish_outside_the_swarm_prefix(signer):
    async def act(nc):
        await nc.publish("outside.events", b"x")

    assert _violations(signer, _unscoped(signer, "m1"), act, refused=True) == [
        'nats: permissions violation for publish to "outside.events"'
    ]


def test_a_member_credential_cannot_subscribe_outside_the_swarm_prefix(signer):
    async def act(nc):
        await nc.subscribe("outside.>")

    assert _violations(signer, _unscoped(signer, "m1"), act, refused=True) == [
        'nats: permissions violation for subscription to "outside.>"'
    ]


def test_a_member_credential_cannot_read_the_replies_of_other_members(signer):
    async def act(nc):
        await nc.subscribe("_INBOX.>")

    assert _violations(signer, _unscoped(signer, "m1"), act, refused=True) == [
        'nats: permissions violation for subscription to "_inbox.>"'
    ]


@pytest.mark.parametrize("verb", ["DELETE", "PURGE", "UPDATE"])
def test_a_member_credential_cannot_change_a_stream(signer, verb):
    subject = f"$JS.API.STREAM.{verb}.AGENTIHOOKS_EVENTS"

    async def act(nc):
        await nc.publish(subject, b"{}")

    assert _violations(signer, _unscoped(signer, "m1"), act, refused=True) == [
        f'nats: permissions violation for publish to "{subject.lower()}"'
    ]


def _signed(signer: nats_grant.Signer, name: str, claims: dict) -> str:
    user = nkey.create(nkey.USER)
    return nkey.creds(nkey.encode_jwt(signer.account, user.public, name, claims), user.seed)


def _publish_refusals(signer: nats_grant.Signer, credentials: str, *published: str) -> list[str]:
    async def act(nc: Any) -> None:
        for subject in published:
            await nc.publish(subject, b"{}")

    return _violations(signer, credentials, act, refused=True)


def _member(signer: nats_grant.Signer, scope: str) -> str:
    if scope == "unscoped":
        return _unscoped(signer, "m1")
    return _signed(signer, "hive-m1", nats_grant.member_claims("UMEMBER", ("rig",), member="m1"))


def _on_wire(logical: str, wire: bool) -> str:
    from scripts.events.scope import scoped_subject

    return scoped_subject("rig", "events", logical) if wire else logical


@pytest.mark.feature("hub-only-execution-stop")
@pytest.mark.parametrize(("scope", "wire"), [("unscoped", False), ("scoped", False), ("scoped", True)])
@pytest.mark.parametrize(
    "stop", ["swarm.rig.execution.stop.h2", "swarm.rig.execution.stop.m1", "swarm.rig.execution.stop"]
)
def test_a_member_credential_cannot_publish_an_execution_stop_for_any_hive(
    signer: nats_grant.Signer, scope: str, wire: bool, stop: str
) -> None:
    allowed = [_on_wire("swarm.rig.execution.started", wire)]
    refused = _on_wire(stop, wire)

    assert _publish_refusals(signer, _member(signer, scope), *allowed, refused) == [
        f'nats: permissions violation for publish to "{refused}"'
    ]


@pytest.mark.feature("hub-only-execution-stop")
@pytest.mark.parametrize("wire", [False, True])
def test_the_hub_credential_publishes_an_execution_stop_for_a_hive(signer: nats_grant.Signer, wire: bool) -> None:
    hub = _signed(signer, "hub", nats_grant.controller_claims())

    assert _publish_refusals(signer, hub, _on_wire("swarm.rig.execution.stop.h2", wire), "outside.events") == [
        'nats: permissions violation for publish to "outside.events"'
    ]


@pytest.mark.feature("hive-own-exit-subject")
@pytest.mark.parametrize("scope", ["unscoped", "scoped"])
def test_a_member_credential_reports_an_exit_on_its_own_subject(signer: nats_grant.Signer, scope: str) -> None:
    async def act(nc: Any) -> None:
        await nc.publish("exits.rig.m1", b"{}")

    assert _violations(signer, _member(signer, scope), act) == []


@pytest.mark.feature("hive-own-exit-subject")
@pytest.mark.parametrize("scope", ["unscoped", "scoped"])
@pytest.mark.parametrize("subject", ["exits.rig.h2", "swarm.rig.execution.exited", "swarm.rig.events.execution.exited"])
def test_a_member_credential_cannot_report_an_exit_on_another_subject(
    signer: nats_grant.Signer, scope: str, subject: str
) -> None:
    assert _publish_refusals(signer, _member(signer, scope), subject) == [
        f'nats: permissions violation for publish to "{subject}"'
    ]


@pytest.mark.feature("hive-own-exit-subject")
def test_the_hub_credential_serves_every_hive_exit_subject() -> None:
    claims = nats_grant.controller_claims()

    assert "exits.*.*" in claims["sub"]["allow"]
    assert "swarm.>" in claims["pub"]["allow"]


@pytest.mark.feature("master-google-grant")
@pytest.mark.parametrize("scope", ["unscoped", "scoped"])
def test_a_member_credential_asks_for_a_master_grant_only_as_its_own_hive(
    signer: nats_grant.Signer, scope: str
) -> None:
    assert _publish_refusals(signer, _member(signer, scope), "grants.rig.m1", "grants.rig.h2") == [
        'nats: permissions violation for publish to "grants.rig.h2"'
    ]


@pytest.mark.feature("master-google-grant")
def test_the_hub_credential_serves_every_grant_subject_and_keeps_its_bucket() -> None:
    claims = nats_grant.controller_claims()

    assert "grants.*.*" in claims["sub"]["allow"]
    assert "$KV.hub-master-grants.>" in claims["pub"]["allow"]


@pytest.mark.feature("controller-moves-record-lead")
def test_only_the_controller_moves_the_lead_and_only_of_the_two_record_stores() -> None:
    def moves(claims: dict[str, Any]) -> list[str]:
        return [subject for subject in claims["pub"]["allow"] if "LEADER" in subject]

    assert moves(nats_grant.controller_claims()) == [
        "$JS.API.STREAM.LEADER.STEPDOWN.KV_swarm-records",
        "$JS.API.STREAM.LEADER.STEPDOWN.KV_swarm-login-records",
    ]
    assert moves(nats_grant.member_claims("UMEMBER")) == []


@pytest.mark.feature("hub-grant-names-every-reactor-store")
def test_the_controller_opens_and_writes_every_current_bucket(signer: nats_grant.Signer) -> None:
    import asyncio

    import nats as nats_client

    from scripts.events.nats import auth_options

    async def run() -> None:
        admin = await nats_client.connect(signer.url, **auth_options(_user_creds(signer.account, "admin")))
        controller = await nats_client.connect(
            signer.url, **auth_options(_signed(signer, "controller", nats_grant.controller_claims()))
        )
        try:
            for bucket in nats_grant.CONTROLLER_BUCKETS:
                await admin.jetstream().create_key_value(bucket=bucket)
                opened = await controller.jetstream().key_value(bucket)
                await opened.put("proof", b"kept")
                assert (await opened.get("proof")).value == b"kept"
        finally:
            await controller.close()
            await admin.close()

    asyncio.run(run())


@pytest.mark.feature("hub-grant-names-every-reactor-store")
@pytest.mark.parametrize("subject", ["$KV.inbox_legacy.proof", "$JS.API.STREAM.PURGE.KV_inbox_legacy"])
def test_the_controller_is_refused_on_the_retired_inbox_bucket(signer: nats_grant.Signer, subject: str) -> None:
    credentials = _signed(signer, "controller", nats_grant.controller_claims())
    seen = _publish_refusals(signer, credentials, subject)
    assert len(seen) == 1 and "permissions violation" in seen[0].lower()


@pytest.mark.feature("controller-moves-streams-off-a-server")
def test_only_the_controller_asks_a_stream_to_leave_a_server() -> None:
    def leaves(allowed: Iterable[str]) -> list[str]:
        return [subject for subject in allowed if overlaps(subject, "$JS.API.STREAM.PEER.EVACUATE.ANY")]

    assert leaves(nats_grant.controller_claims()["pub"]["allow"]) == ["$JS.API.STREAM.PEER.EVACUATE.*"]
    for others in (
        nats_grant.member_claims("UMEMBER")["pub"]["allow"],
        nats_grant.member_claims("UMEMBER", ("rig",), member="m1", master=True, state_admin=True)["pub"]["allow"],
        nats_grant.hive_join_claims("UJOIN")["pub"]["allow"],
        LEDGER_PUBLISH,
    ):
        assert leaves(others) == []


def _refused(signer: nats_grant.Signer, credentials: str) -> list[str]:
    import asyncio

    import nats as nats_client

    from scripts.events import nats

    errors = []

    async def attempt() -> None:
        async def collect(exc):
            errors.append(str(exc).lower())

        nc = await nats_client.connect(
            signer.url, allow_reconnect=False, error_cb=collect, **nats.auth_options(credentials)
        )
        js = nc.jetstream(timeout=1)
        try:
            for create in (
                js.add_stream(name="ROGUE", subjects=["rogue.>"]),
                js.add_consumer(nats.EVENT_STREAM, durable_name="rogue"),
            ):
                with pytest.raises(nats_client.errors.TimeoutError):
                    await create
            for _ in range(100):
                if len(errors) >= 2:
                    break
                await asyncio.sleep(0.05)
        finally:
            await nc.close()

    asyncio.run(attempt())
    return errors


def test_a_member_takes_hub_offered_work_but_is_refused_creating_a_stream_or_durable(admin, signer):
    from scripts.events import nats
    from scripts.events.config import QueuePolicy
    from scripts.events.envelope import Envelope
    from scripts.hive import buckets

    hub = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub")))
    member = nats.open_bus(
        BusConfig(backend="nats", url=signer.url, credentials=_unscoped(signer, "m1"), provision=False)
    )
    try:
        policy = QueuePolicy()
        with pytest.raises(nats.NotFoundError):
            member.queue("swarm.rig.ready.eng", policy)
        buckets.provision(hub)
        event = Envelope("offer-1", "task.ready", "rig", "task", "t1", 0, 1, "readiness", {"lane": "eng"})
        hub.queue("swarm.rig.ready.eng", policy).offer(event)
        delivery = member.queue("swarm.rig.ready.eng", policy).take(1_000)
        assert delivery.event.id == "offer-1"
        delivery.ack()
        for bucket in buckets.NAMES:
            store = member.state(bucket)
            assert store.create("k", b"v") == 1
            assert store.update("k", b"w", 1) == 2
            assert store.get("k").value == b"w"
            assert [entry.value for entry in store.watch("k")] == [b"v", b"w"]
        assert member.events.publish("swarm.rig.execution.started", event)
        assert member.dead.publish("dead.rig", event)
    finally:
        member.close()
        hub.close()
    refused = " ".join(_refused(signer, _unscoped(signer, "m1")))
    assert 'permissions violation for publish to "$js.api.stream.create.rogue"' in refused
    durable = f'"$js.api.consumer.durable.create.{nats.EVENT_STREAM}.rogue"'.lower()
    assert f"permissions violation for publish to {durable}" in refused


def test_hive_members_share_account_capacity_through_the_hub_slot_service(admin, signer, capfd):
    from scripts.events import nats
    from scripts.hive import account_slots, buckets
    from scripts.hub import slots

    hub = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub")))
    members = [
        nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_unscoped(signer, name), provision=False))
        for name in ("m1", "m2")
    ]
    try:
        buckets.provision(hub)
        slots.serve(hub, clock=lambda: 1000)
        report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
        first = account_slots.Remote(account_slots.asker(members[0], "rig", "m1"), "m1", lambda: report)
        second = account_slots.Remote(account_slots.asker(members[1], "other", "m2"), "m2", lambda: report)
        assert first.take("one", "claude") == "a"
        assert second.take("two", "claude") is None
        posing = account_slots.Remote(account_slots.asker(members[1], "rig", "m1", 500), "m1")
        with pytest.raises(TimeoutError, match="^request to 'slots.rig.m1' timed out after 500 ms$"):
            posing.release("one", "claude", "a")
        refusal = "slot request names hive 'm2' but the sending credential is bound to hive 'm1'"
        with pytest.raises(account_slots.Unavailable, match=f"^{refusal}$"):
            account_slots.Remote(account_slots.asker(members[0], "rig", "m1"), "m2").release("one", "claude", "a")
        assert f"hub: refused a release in swarm rig: {refusal}\n" in capfd.readouterr().err
        assert second.take("two", "claude") is None
        first.release("one", "claude", "a")
        assert second.take("two", "claude") == "a"
    finally:
        for member in members:
            member.close()
        hub.close()


@pytest.mark.parametrize("bucket", ["account-slots", "hive-slot-accounts"])
def test_a_member_credential_cannot_read_the_hub_owned_account_buckets(signer, bucket):
    async def act(nc):
        await nc.publish(f"$JS.API.STREAM.INFO.KV_{bucket}", b"")
        await nc.publish(f"$KV.{bucket}.key", b"")

    seen = " ".join(_violations(signer, _unscoped(signer, "m1"), act, refused=True)).lower()
    assert f'permissions violation for publish to "$js.api.stream.info.kv_{bucket}"' in seen


def test_a_hive_endpoint_without_a_signer_mints_no_bus_credential(admin):
    member = auth.mint(admin, "h1")
    grant = _refresh(admin, None, member["ledger_credential"])
    assert grant["id"] == member["id"]
    assert "nats_credentials" not in grant


def test_removing_a_member_revokes_its_bus_credential(admin, signer):
    member = auth.mint(admin, "h1")
    other = auth.mint(admin, "h2")
    listed = replace(signer, member_swarms={member["id"]: ("rig",), other["id"]: ("rig",)})
    creds = _refresh(admin, listed, member["ledger_credential"])["nats_credentials"]
    kept = _refresh(admin, listed, other["ledger_credential"])["nats_credentials"]
    assert remove.revoke(admin, member["id"], signer, dry_run=True) == [
        f"would revoke the NATS credential of {member['id']}",
        f"would revoke member {member['id']}",
    ]
    assert admin.hgetall(nats_grant.REVOKED) == {}
    lines = remove.revoke(admin, member["id"], signer)
    assert lines == [
        f"revoked the NATS credential of {member['id']}",
        f"revoked member {member['id']}",
    ]
    assert not _opens(signer, creds)
    assert _opens(signer, kept)
    revoked = admin.hgetall(nats_grant.REVOKED)
    assert set(revoked) == {nats_grant.member_user(signer, member["id"]).public}
    assert remove.revoke(admin, member["id"], signer) == [f"{member['id']} holds no member credential"]
    assert admin.hgetall(nats_grant.REVOKED) == revoked


def test_a_claims_update_the_server_refuses_raises(signer):
    with pytest.raises(auth.HiveError, match=r"^NATS refused the account update \(jwt update resulted in error"):
        nats_grant.push(signer, "not.a.jwt")


def test_a_failed_push_keeps_the_revocation_for_the_next_push(admin, signer, monkeypatch):
    monkeypatch.setattr(nats_grant, "PUSH_TIMEOUT_S", 0.05)
    unreachable = nats_grant.Signer(
        signer.operator,
        signer.account,
        signer.system_credentials,
        f"nats://127.0.0.1:{nats_server.free_port()}",
        signer.trusted_operator,
    )
    with pytest.raises(TimeoutError):
        nats_grant.revoke(admin, unreachable, "m1")
    assert set(admin.hgetall(nats_grant.REVOKED)) == {nats_grant.member_user(signer, "m1").public}


@pytest.mark.feature("hive-both-stores")
def test_a_second_hive_remove_sends_the_bus_revocation_nats_missed_and_only_that_one(
    admin: Any, signer: nats_grant.Signer, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = auth.mint(admin, "h1")["id"]
    sent = nats_grant.push

    def down(*_: object) -> None:
        raise TimeoutError

    monkeypatch.setattr(nats_grant, "push", down)
    still = f"the NATS credential of {member} may still work"
    for _ in range(2):
        with pytest.raises(auth.HiveError, match=f"{still} \\(TimeoutError\\)"):
            remove.revoke(admin, member, signer)
    gone = f"{member} holds no member credential"
    planned = f"would revoke the NATS credential of {member}"
    assert remove.revoke(admin, member, signer, dry_run=True) == [planned, gone]
    with pytest.raises(auth.HiveError, match=f"{still} \\(AGENTIHOOKS_NATS_SIGNER names no signer here\\)"):
        remove.revoke(admin, member)

    monkeypatch.setattr(nats_grant, "push", sent)
    assert remove.revoke(admin, member, signer) == [f"revoked the NATS credential of {member}", gone]
    assert remove.revoke(admin, member, signer) == [gone]
    assert remove.revoke(admin, member) == [gone]


def test_a_role_credential_named_in_openbao_opens_the_bus(signer, monkeypatch):
    role = _user_creds(signer.account, "ledger")
    reads = []
    monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (reads.append(path), ({"credentials": role}, 1))[1])
    environ = {
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": signer.url,
        "AGENTIHOOKS_BUS_CREDENTIALS": "openbao:k8s/agentihooks-swarm-nats-ledger",
        "OPENBAO_URL": "https://bao.example",
        "OPENBAO_TOKEN": "t",
    }
    config = BusConfig.from_environ(environ)
    assert reads == ["k8s/agentihooks-swarm-nats-ledger"]
    assert config.credentials == role
    assert _opens(signer, config.credentials)


def test_revoke_refuses_an_account_update_from_an_untrusted_operator(admin, signer):
    member = auth.mint(admin, "h1")
    listed = replace(signer, member_swarms={member["id"]: ("rig",)})
    creds = _refresh(admin, listed, member["ledger_credential"])["nats_credentials"]
    stranger = nkey.create(nkey.OPERATOR)
    untrusted = nats_grant.Signer(
        stranger, signer.account, signer.system_credentials, signer.url, signer.trusted_operator
    )
    message = (
        f"refusing to push an account update issued by {stranger.public}, "
        f"which is not the trusted operator {signer.trusted_operator}"
    )
    with pytest.raises(auth.HiveError) as refused:
        nats_grant.revoke(admin, untrusted, member["id"])
    assert str(refused.value) == message
    assert _opens(signer, creds)
    assert _opens(signer, _refresh(admin, listed, member["ledger_credential"])["nats_credentials"])


def test_the_trusted_operator_signs_the_revoking_account_update(admin, signer, monkeypatch):
    pushed = []
    monkeypatch.setattr(nats_grant, "push", lambda signed, jwt: pushed.append((signed, jwt)))
    nats_grant.revoke(admin, signer, "m1")
    [(signed, jwt)] = pushed
    claims = nkey.claims(jwt)
    assert signed is signer
    assert (claims["iss"], claims["sub"]) == (signer.trusted_operator, signer.account.public)


def test_claims_reads_the_payload_of_a_jwt():
    operator = nkey.create(nkey.OPERATOR)
    claims = nkey.claims(nkey.encode_jwt(operator, "subject", "n", {"type": "account"}))
    assert (claims["iss"], claims["sub"], claims["name"], claims["nats"]) == (
        operator.public,
        "subject",
        "n",
        {"type": "account"},
    )


@pytest.mark.parametrize("payload", [b'{"a":1}', b'{"ab":1}', b'{"abc":1}'])
def test_claims_reads_a_payload_of_every_padding_length(payload):
    assert nkey.claims(f"a.{nkey.b64(payload)}.c") == json.loads(payload)


@pytest.mark.parametrize(
    "jwt",
    [
        "",
        "one",
        "a.!!!.c",
        f"a.{nkey.b64(b'{}')}.c.d",
        f"a.{nkey.b64(b'{}')}",
        f"a.{nkey.b64(b'[1]')}.c",
        f"a.{nkey.b64(b'not json')}.c",
    ],
)
def test_claims_refuses_a_malformed_jwt(jwt):
    with pytest.raises(nkey.NkeyError, match="^not a JWT with a claims object$"):
        nkey.claims(jwt)


def _signer_record(operator, account) -> dict:
    return {"operator_seed": operator.seed, "account_seed": account.seed, "system_credentials": "c", "url": "u"}


SIGNER_PATH = "agentihooks/hub/nats-signer"
TRUSTED = nkey.create(nkey.OPERATOR).public
BAO_ENV = {"OPENBAO_URL": "https://bao.example", "OPENBAO_TOKEN": "t", nats_grant.TRUSTED_OPERATOR_ENV: TRUSTED}


def test_the_signer_comes_from_the_openbao_record_named_by_reference(monkeypatch):
    operator, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    record = _signer_record(operator, account)
    expected = (openbao_kv.OpenBao("https://bao.example", "t"), SIGNER_PATH)
    monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (record, 1) if (bao, path) == expected else None)
    environ = {nats_grant.SIGNER_ENV: SIGNER_PATH, **BAO_ENV}
    assert nats_grant.from_environ(environ) == nats_grant.Signer(operator, account, "c", "u", TRUSTED)
    assert nats_grant.from_environ({}) is None


def test_the_trusted_operator_never_comes_from_the_signer_record(monkeypatch):
    operator, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    record = {**_signer_record(operator, account), "trusted_operator": operator.public}
    monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (record, 1))
    assert nats_grant.from_environ({nats_grant.SIGNER_ENV: SIGNER_PATH, **BAO_ENV}).trusted_operator == TRUSTED


@pytest.mark.parametrize("trusted", [None, ""])
def test_a_signer_needs_the_trusted_operator_from_the_environment(monkeypatch, trusted):
    reads = []
    monkeypatch.setattr(openbao_kv, "read", lambda bao, found: reads.append(found))
    environ = {nats_grant.SIGNER_ENV: SIGNER_PATH, **BAO_ENV, nats_grant.TRUSTED_OPERATOR_ENV: trusted}
    if trusted is None:
        del environ[nats_grant.TRUSTED_OPERATOR_ENV]
    with pytest.raises(auth.HiveError) as refused:
        nats_grant.from_environ(environ)
    assert str(refused.value) == (
        "AGENTIHOOKS_NATS_SIGNER is set, so AGENTIHOOKS_NATS_TRUSTED_OPERATOR must name "
        "the operator public key the NATS server trusts"
    )
    assert reads == []


@pytest.mark.parametrize(
    "path",
    [
        "k8s/nats-signer",
        "agentihooks/nats-signer",
        "agentihooks/hub",
        "agentihooks/hub/",
        "x/agentihooks/hub/s",
        "agentihooks/hub/../../k8s/x",
        "agentihooks/hub/a/../b",
        "agentihooks/hub/./s",
        "agentihooks/hub//s",
        "agentihooks/hub/s/",
        "agentihooks/hub/%2e%2e/k8s/x",
        "agentihooks/hub/%2e%2e%2fk8s%2fx",
    ],
)
def test_a_signer_record_outside_the_hub_path_is_refused(monkeypatch, path):
    reads = []
    monkeypatch.setattr(openbao_kv, "read", lambda bao, found: reads.append(found))
    with pytest.raises(auth.HiveError) as refused:
        nats_grant.from_environ({nats_grant.SIGNER_ENV: path, **BAO_ENV})
    assert str(refused.value) == (
        f"the NATS signer record {path} holds the system account credential, "
        "so it must live under the OpenBao path agentihooks/hub/ that only the hub role reads"
    )
    assert reads == []


def test_a_nested_signer_record_under_the_hub_path_is_read(monkeypatch):
    reads = []
    record = _signer_record(nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT))
    monkeypatch.setattr(openbao_kv, "read", lambda bao, found: (reads.append(found), (record, 1))[1])
    nats_grant.from_environ({nats_grant.SIGNER_ENV: "agentihooks/hub/a/b", **BAO_ENV})
    assert reads == ["agentihooks/hub/a/b"]


def test_a_signer_record_missing_a_field_is_refused(monkeypatch):
    record = _signer_record(nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT))
    del record["system_credentials"]
    monkeypatch.setattr(openbao_kv, "read", lambda bao, path: (record, 1))
    environ = {nats_grant.SIGNER_ENV: SIGNER_PATH, **BAO_ENV}
    with pytest.raises(auth.HiveError, match=f"^the NATS signer record {SIGNER_PATH} cannot be used"):
        nats_grant.from_environ(environ)


def test_a_signer_reference_needs_openbao_settings():
    with pytest.raises(auth.HiveError, match="names an OpenBao record"):
        nats_grant.from_environ({nats_grant.SIGNER_ENV: SIGNER_PATH, nats_grant.TRUSTED_OPERATOR_ENV: TRUSTED})


def _signer_dir(tmp_path, record: dict):
    folder = tmp_path / "nats-signer"
    folder.mkdir()
    for name, value in record.items():
        (folder / name).write_text(value)
    (folder / "..data").mkdir()
    return folder


def test_the_signer_comes_from_the_synced_record_folder_named_by_file(tmp_path, monkeypatch):
    operator, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    reads = []
    monkeypatch.setattr(openbao_kv, "read", lambda bao, found: reads.append(found))
    folder = _signer_dir(tmp_path, _signer_record(operator, account))
    environ = {nats_grant.SIGNER_ENV: f"file:{folder}", nats_grant.TRUSTED_OPERATOR_ENV: TRUSTED}
    assert nats_grant.FILE_SCHEME == "file:"
    assert nats_grant.from_environ(environ) == nats_grant.Signer(operator, account, "c", "u", TRUSTED)
    assert reads == []


def test_a_synced_signer_record_reads_its_member_swarms_as_json(tmp_path):
    record = {
        **_signer_record(nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)),
        "member_swarms": '{"h1": ["s1"]}',
    }
    folder = _signer_dir(tmp_path, record)
    environ = {nats_grant.SIGNER_ENV: f"file:{folder}", nats_grant.TRUSTED_OPERATOR_ENV: TRUSTED}
    assert nats_grant.from_environ(environ).member_swarms == {"h1": ("s1",)}


def test_a_synced_signer_needs_the_trusted_operator(tmp_path):
    folder = _signer_dir(tmp_path, _signer_record(nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)))
    with pytest.raises(auth.HiveError) as refused:
        nats_grant.from_environ({nats_grant.SIGNER_ENV: f"file:{folder}"})
    assert str(refused.value) == (
        "AGENTIHOOKS_NATS_SIGNER is set, so AGENTIHOOKS_NATS_TRUSTED_OPERATOR must name "
        "the operator public key the NATS server trusts"
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda record: record.pop("system_credentials"),
        lambda record: record.update(operator_seed="nope"),
        lambda record: record.update(member_swarms="{"),
        lambda record: record.update(member_swarms="[]"),
    ],
)
def test_an_unusable_synced_signer_record_is_refused(tmp_path, change):
    record = _signer_record(nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT))
    change(record)
    folder = _signer_dir(tmp_path, record)
    environ = {nats_grant.SIGNER_ENV: f"file:{folder}", nats_grant.TRUSTED_OPERATOR_ENV: TRUSTED}
    with pytest.raises(
        auth.HiveError, match=f"^(the NATS signer file {folder} cannot be used \\(|member_swarms must map)"
    ):
        nats_grant.from_environ(environ)


def test_a_missing_synced_signer_folder_is_refused(tmp_path):
    environ = {nats_grant.SIGNER_ENV: f"file:{tmp_path / 'gone'}", nats_grant.TRUSTED_OPERATOR_ENV: TRUSTED}
    with pytest.raises(auth.HiveError, match=f"^the NATS signer file {tmp_path / 'gone'} cannot be used \\("):
        nats_grant.from_environ(environ)


def test_refresh_writes_the_bus_credential_beside_the_member_env(tmp_path):
    grant = {"id": "m1", "ledger_credential": "l", "redis_url": "r", "nats_credentials": "creds text"}
    env = auth.write_env(tmp_path, "https://hive", grant).read_text()
    creds = tmp_path / auth.NATS_CREDS_FILE
    assert creds.read_text() == "creds text"
    assert oct(creds.stat().st_mode & 0o777) == "0o600"
    assert env.endswith(f"AGENTIHOOKS_BUS_CREDENTIALS={creds}\nAGENTIHOOKS_BUS_BIND=1\n")
    env = auth.write_env(tmp_path, "https://hive", {**grant, "nats_credentials": None}).read_text()
    assert creds.read_text() == "creds text"
    assert env.endswith(f"AGENTIHOOKS_BUS_CREDENTIALS={creds}\nAGENTIHOOKS_BUS_BIND=1\n")


def test_a_grant_for_another_member_drops_the_bus_credential_saved_for_the_previous_one(tmp_path):
    grant = {"id": "m1", "ledger_credential": "l", "redis_url": "r", "nats_credentials": "creds text"}
    auth.write_env(tmp_path, "https://hive", grant)
    env = auth.write_env(tmp_path, "https://hive", {**grant, "id": "m2", "nats_credentials": None}).read_text()
    assert "AGENTIHOOKS_BUS_CREDENTIALS" not in env
    assert not (tmp_path / auth.NATS_CREDS_FILE).exists()


def test_a_bus_credential_with_no_saved_membership_is_dropped(tmp_path):
    (tmp_path / auth.NATS_CREDS_FILE).write_text("creds text")
    assert auth.kept_bus(tmp_path, "m1") is None


def test_a_kept_bus_credential_carries_the_saved_scope_as_written(tmp_path):
    (tmp_path / auth.NATS_CREDS_FILE).write_text("creds text")
    (tmp_path / auth.ENV_FILE).write_text(
        "AGENTIHOOKS_HIVE_ID=m1\nAGENTIHOOKS_BUS_SCOPED=1\nAGENTIHOOKS_BUS_SWARMS=demo,${UNSET_SWARM}x\n"
    )
    assert auth.kept_bus(tmp_path, "m1") == {
        "bus_credentials": str(tmp_path / auth.NATS_CREDS_FILE),
        "bus_scoped": True,
        "bus_swarms": ["demo", "${UNSET_SWARM}x"],
    }


def test_a_grant_without_a_bus_credential_and_no_saved_one_names_none(tmp_path):
    grant = {"id": "m1", "ledger_credential": "l", "redis_url": "r", "nats_credentials": None}
    env = auth.write_env(tmp_path, "https://hive", grant).read_text()
    assert "AGENTIHOOKS_BUS_CREDENTIALS" not in env
    assert "AGENTIHOOKS_BUS_BIND" not in env
    assert not (tmp_path / auth.NATS_CREDS_FILE).exists()


@pytest.fixture
def wired(admin, monkeypatch):
    from scripts.hive import cli

    signed, revoked = object(), []
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(nats_grant, "from_environ", lambda environ: signed)
    monkeypatch.setattr(
        nats_grant, "revoke", lambda redis, signer, member: (revoked.append((redis, signer, member)), "bus")[1]
    )
    return cli, signed, revoked


def test_hive_revoke_revokes_the_bus_credential_then_the_member(admin, wired, capsys):
    cli, signed, revoked = wired
    member = auth.mint(admin, "h1")
    assert cli.main(["revoke", member["id"]]) == 0
    assert capsys.readouterr().out == f"bus\nrevoked {member['id']}\n"
    assert revoked == [(admin, signed, member["id"])]
    assert auth.member(admin, member["id"]) is None


@pytest.mark.feature("hive-both-stores")
@pytest.mark.parametrize("command", ["revoke", "remove"])
def test_a_nats_outage_never_keeps_the_record_of_a_revoked_member(
    admin: Any, wired: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    cli, signed, revoked = wired
    member = auth.mint(admin, "h1")
    missed = (
        f"the NATS credential of {member['id']} may still work (TimeoutError); "
        f"agentihooks hive revoke {member['id']} ends it"
    )

    def down(*_: object) -> str:
        raise TimeoutError

    with monkeypatch.context() as outage:
        outage.setattr(nats_grant, "revoke", down)
        if command == "revoke":
            assert cli.main(["revoke", member["id"]]) == 1
            first = capsys.readouterr().err
        else:
            with pytest.raises(auth.HiveError) as refused:
                remove.revoke(admin, member["id"], signed)
            first = f"hive revoke refused: {refused.value}\n"
        ended = f"the member {member['id']} is revoked"
        assert first == f"hive revoke refused: {missed}; {ended}\n"
        assert auth.ledger_member(admin, member["ledger_credential"]) is None
        assert cli.main(["revoke", member["id"]]) == 1
        assert capsys.readouterr().err == f"hive revoke refused: {missed}\n"

    assert cli.main(["revoke", member["id"]]) == 0
    assert revoked == [(admin, signed, member["id"])]


def test_hive_remove_and_serve_carry_the_signer(admin, wired, monkeypatch):
    cli, signed, _ = wired
    plans, served = [], []
    monkeypatch.setenv(openbao_kv.URL_ENV, "https://bao.example")
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, "t")
    monkeypatch.setattr(remove, "remove", lambda store, bao, plan, host: (plans.append(plan), [])[1])
    assert cli.main(["remove", auth.mint(admin, "h1")["id"]]) == 0
    assert [plan.signer for plan in plans] == [signed]

    def make_server(*args, **kwargs):
        served.append(kwargs["signer"])
        return SimpleNamespace(server_address=("127.0.0.1", 1), serve_forever=lambda: None)

    monkeypatch.setattr(server, "make_server", make_server)
    monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://own:6379/0")
    assert cli.main(["serve"]) == 0
    assert [loader() for loader in served] == [signed]


def test_remove_revokes_with_the_plan_signer(admin, monkeypatch):
    signed, calls = object(), []
    for step in ("drain", "forget", "unbank", "unmanifest"):
        monkeypatch.setattr(remove, step, lambda *args: [])
    monkeypatch.setattr(remove.machine, "forget", lambda *args: [])
    monkeypatch.setattr(remove.machine, "targets", lambda run: {})
    monkeypatch.setattr(remove, "revoke", lambda *args: (calls.append(args), ["revoked"])[1])
    store = SimpleNamespace(redis=admin)
    plan = remove.Plan("m1", "h1", "k8s/agentihooks-hive-h1", signer=signed)
    assert remove.remove(store, None, plan, remove.Host()) == [
        "host: herdr holds no machine h1, so there is no SSH route to stop its services on",
        "member: revoked",
        f"signer: {remove.NO_SIGNER}",
    ]
    assert calls == [(admin, "m1", signed, False, None)]


def _claims(jwt: str) -> dict:
    import base64

    segment = jwt.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))


def _offline_signer() -> nats_grant.Signer:
    operator = nkey.create(nkey.OPERATOR)
    return nats_grant.Signer(operator, nkey.create(nkey.ACCOUNT), "creds", "nats://hub:4222", operator.public)


@pytest.mark.feature("hive-mint-refuses-unscoped-signer")
def test_a_mint_against_a_signer_record_without_member_swarms_is_refused() -> None:
    with pytest.raises(auth.HiveError) as refused:
        nats_grant.mint(_offline_signer(), "m1")
    assert str(refused.value) == (
        "the hub signer record has no member_swarms field, so it scopes no member; it mints no unscoped bus credential"
    )


@pytest.mark.feature("hive-mint-refuses-unscoped-signer")
def test_a_mint_against_a_signer_record_with_member_swarms_is_unchanged() -> None:
    signed = replace(_offline_signer(), member_swarms={"m1": ("rig",)})
    jwt, user = nkey.parse_creds(nats_grant.mint(signed, "m1"))
    assert user.public == nats_grant.member_user(signed, "m1").public
    assert _claims(jwt)["nats"] == nats_grant.member_claims(user.public, ("rig",), member="m1")


@pytest.mark.feature("hive-mint-refuses-unscoped-signer")
def test_a_refresh_against_a_signer_record_without_member_swarms_is_refused_before_rotating(admin: Any) -> None:
    member = auth.mint(admin, "h1")
    with pytest.raises(auth.HiveError) as refused:
        server._grant(admin, member["ledger_credential"], _offline_signer())
    assert str(refused.value) == (
        "the hub signer record has no member_swarms field, so it scopes no member; it mints no unscoped bus credential"
    )
    assert _refresh(admin, _offline_signer(), member["ledger_credential"]) == {"error": str(refused.value)}


def test_a_member_credential_carries_exactly_the_hive_member_claims() -> None:
    signed = _offline_signer()
    jwt, user = nkey.parse_creds(_unscoped(signed, "m1"))
    claims = _claims(jwt)
    assert (claims["iss"], claims["sub"], claims["name"]) == (signed.account.public, user.public, "hive-m1")
    buckets = (
        "spoke-work",
        "spoke-pending",
        "hive-presence",
        "hive-executions",
        "execution-starts",
        "inbox",
    )
    publish = [
        "swarm.*.execution.>",
        "dead.*",
        "dead.*.*",
        "$JS.API.INFO",
        "$JS.API.STREAM.MSG.GET.AGENTIHOOKS-DEAD",
        "$JS.API.STREAM.MSG.GET.AGENTIHOOKS_DEAD",
        "$JS.API.STREAM.INFO.AGENTIHOOKS-EVENTS",
        "$JS.API.STREAM.INFO.AGENTIHOOKS_EVENTS",
        "$JS.API.STREAM.INFO.AGENTIHOOKS-DEAD",
        "$JS.API.STREAM.INFO.AGENTIHOOKS_DEAD",
        "$JS.API.CONSUMER.INFO.>",
        "$JS.API.CONSUMER.MSG.NEXT.>",
        "$JS.ACK.>",
        *(f"$KV.{bucket}.>" for bucket in buckets),
        *(f"$JS.API.STREAM.INFO.KV_{bucket}" for bucket in buckets),
        *(f"$JS.API.STREAM.MSG.GET.KV_{bucket}" for bucket in buckets),
        "slots.*.m1",
        "exits.*.m1",
        "grants.*.m1",
        "$KV.scheduler-m1.>",
        "$JS.API.STREAM.INFO.KV_scheduler-m1",
        "$JS.API.STREAM.MSG.GET.KV_scheduler-m1",
        *(
            f"$JS.API.{verb}.KV_{bucket}"
            for bucket in ("metrics-interval", "fleet-checkpoint", "routing", "names", "operator-words", "hives")
            for verb in ("STREAM.INFO", "STREAM.MSG.GET", "CONSUMER.CREATE")
        ),
        "$KV.hives.m1",
        *nats_grant.swarm_record_publish("m1"),
    ]
    assert claims["nats"] == {
        "type": "user",
        "version": 2,
        "pub": {"allow": publish, "deny": list(nats_grant.MEMBER_DENY)},
        "sub": {"allow": [f"_INBOX.{user.public}.>", "agentihooks.bell.*"]},
        "subs": -1,
        "data": -1,
        "payload": -1,
    }
    assert not [subject for subject in publish if ".STREAM.CREATE" in subject]
    assert [subject for subject in publish if ".CONSUMER.CREATE" in subject] == [
        f"$JS.API.CONSUMER.CREATE.KV_{bucket}"
        for bucket in (
            "metrics-interval",
            "fleet-checkpoint",
            "routing",
            "names",
            "operator-words",
            "hives",
            "swarm-records",
        )
    ]


def test_a_role_credential_keeps_the_unrestricted_user_claims():
    assert nats_grant.user_claims() == {
        "type": "user",
        "version": 2,
        "pub": {},
        "sub": {},
        "subs": -1,
        "data": -1,
        "payload": -1,
    }


@pytest.mark.parametrize("revocations", [{}, {"UA": 7}])
def test_the_account_jwt_carries_exactly_the_account_claims(revocations):
    signed = _offline_signer()
    claims = _claims(nats_grant.account_jwt(signed.operator, signed.account, revocations))
    assert (claims["iss"], claims["sub"], claims["name"]) == (signed.operator.public, signed.account.public, "SWARM")
    assert claims["nats"] == {
        "type": "account",
        "version": 2,
        "limits": nats_grant.ACCOUNT_LIMITS,
        "default_permissions": {"pub": {}, "sub": {}},
        **({"revocations": revocations} if revocations else {}),
    }
    assert nats_grant.ACCOUNT_LIMITS["disk_storage"] == nats_grant.ACCOUNT_LIMITS["mem_storage"] == -1


def test_a_push_connects_once_without_reconnecting_and_bounds_both_waits(monkeypatch):
    import nats as nats_client

    signed = nats_grant.Signer(
        nkey.create(nkey.OPERATOR),
        nkey.create(nkey.ACCOUNT),
        _user_creds(nkey.create(nkey.ACCOUNT), "sys"),
        "nats://x",
        "unused",
    )
    seen = {}

    class Client(Answers):
        async def publish(self, subject: str, payload: bytes, reply: str) -> None:
            seen.setdefault("sent", []).append((subject, payload))
            await super().publish(subject, payload, reply)

        async def close(self) -> None:
            seen["closed"] = True

    async def connect(url, **kwargs):
        named = ("allow_reconnect", "connect_timeout", "inbox_prefix")
        seen["connect"] = (url, {key: kwargs[key] for key in named}, sorted(kwargs))
        return Client([["one"]], [["one"]])

    monkeypatch.setattr(nats_client, "connect", connect)
    nats_grant.push(signed, "a.b.c")
    system = nkey.parse_creds(signed.system_credentials)[1]
    assert seen == {
        "connect": (
            "nats://x",
            {"allow_reconnect": False, "connect_timeout": 10, "inbox_prefix": f"_INBOX.{system.public}"},
            ["allow_reconnect", "connect_timeout", "inbox_prefix", "name", "signature_cb", "user_jwt_cb"],
        ),
        "sent": [("$SYS.REQ.SERVER.PING", b""), ("$SYS.REQ.CLAIMS.UPDATE", b"a.b.c")],
        "closed": True,
    }


def test_a_push_cancels_the_initial_connection_retry_loop(monkeypatch):
    import asyncio

    import nats as nats_client

    from scripts.events import nats

    async def connect(*args, **kwargs):
        await asyncio.sleep(0.1)
        raise AssertionError("connection retry outlived the push deadline")

    monkeypatch.setattr(nats_client, "connect", connect)
    monkeypatch.setattr(nats, "auth_options", lambda credentials: {})
    monkeypatch.setattr(nats_grant, "PUSH_TIMEOUT_S", 0.01)
    with pytest.raises(TimeoutError):
        nats_grant.push(_offline_signer(), "a.b.c")
