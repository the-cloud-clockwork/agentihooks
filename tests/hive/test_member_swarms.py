import hashlib
import io
import json
import urllib.parse
import urllib.request
from types import SimpleNamespace
from typing import TYPE_CHECKING, cast

import pytest

from scripts import openbao_kv
from scripts.events import nkey
from scripts.hive import auth, cli, invite, member_swarms, nats_grant, remove, server
from scripts.swarm.store import PREFIX as SWARMS
from tests.codex_fakes import BAO_TOKEN, BAO_URL, http_error
from tests.hive.test_invite import RECORD, URL, Bao

if TYPE_CHECKING:
    from redis import Redis

    from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit

SIGNER = "agentihooks/hub/nats-signer"
PUBLIC = "rediss://hive.example:6380/2"


@pytest.fixture
def admin():
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


def _bao(fake):
    return openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, fake)


def _signer(listed):
    operator, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    return nats_grant.Signer(operator, account, "system", "nats://127.0.0.1:1", operator.public, listed)


def _password(admin, member_id):
    return admin.acl_getuser(f"hive-{member_id}")["passwords"]


def test_the_signer_path_is_the_hub_openbao_record_or_nothing():
    assert member_swarms.signer_path({}) is None
    assert member_swarms.signer_path({nats_grant.SIGNER_ENV: SIGNER}) == SIGNER


@pytest.mark.parametrize("path", ["file:/run/signer", "k8s/other"])
def test_a_signer_outside_the_hub_openbao_path_has_no_member_swarms_record(path):
    assert member_swarms.signer_path({nats_grant.SIGNER_ENV: path}) is None


def test_named_swarms_win_and_no_name_means_every_swarm(admin):
    admin.sadd(f"{SWARMS}:index", "rig", "alpha")
    assert member_swarms.swarms(admin, ["only"]) == ("only",)
    assert member_swarms.swarms(admin, []) == ("alpha", "rig")


def test_no_swarm_at_all_is_refused(admin):
    with pytest.raises(auth.HiveError) as error:
        member_swarms.swarms(admin, [])
    assert str(error.value) == "no swarm to list: pass --swarm or create a swarm first"


def test_assign_lists_only_unlisted_members_and_keeps_the_rest_of_the_record():
    fake = Bao({SIGNER: {"account_seed": "kept", "member_swarms": {"m1": ["old"]}}})
    added = member_swarms.assign(_bao(fake), SIGNER, ["m1", "m2", "m3"], ("rig", "second"))
    assert added == ["m2", "m3"]
    assert fake.records[SIGNER] == {
        "account_seed": "kept",
        "member_swarms": {"m1": ["old"], "m2": ["rig", "second"], "m3": ["rig", "second"]},
    }


def test_assign_creates_the_entry_on_a_record_without_one_only_when_asked():
    fake = Bao({SIGNER: {"account_seed": "kept"}})
    assert member_swarms.assign(_bao(fake), SIGNER, ["m1"], ("rig",)) == []
    assert fake.written == []
    assert member_swarms.assign(_bao(fake), SIGNER, ["m1"], ("rig",), create=True) == ["m1"]
    assert fake.records[SIGNER] == {"account_seed": "kept", "member_swarms": {"m1": ["rig"]}}


def test_assign_refuses_an_invalid_swarm_and_writes_nothing():
    fake = Bao({SIGNER: {"account_seed": "kept", "member_swarms": {}}})
    with pytest.raises(auth.HiveError) as error:
        member_swarms.assign(_bao(fake), SIGNER, ["m1"], ("bad.name",))
    assert str(error.value).startswith("member_swarms contains an invalid swarm name")
    assert fake.written == []


def test_assign_reports_an_openbao_failure_as_a_hive_error():
    fake = Bao({SIGNER: {"member_swarms": {}}}, fail_writes=True)
    with pytest.raises(auth.HiveError) as error:
        member_swarms.assign(_bao(fake), SIGNER, ["m1"], ("rig",))
    assert str(error.value) == "OpenBao HTTP 503: sealed"


def test_unassign_drops_one_member_and_keeps_the_rest_of_the_record():
    fake = Bao({SIGNER: {"account_seed": "kept", "member_swarms": {"m1": ["rig"], "m2": ["rig"]}}})
    assert member_swarms.unassign(_bao(fake), SIGNER, "m1") is True
    assert fake.records[SIGNER] == {"account_seed": "kept", "member_swarms": {"m2": ["rig"]}}


@pytest.mark.parametrize(
    "records", [{SIGNER: {"member_swarms": {"m2": ["rig"]}}}, {SIGNER: {"account_seed": "kept"}}, {}]
)
def test_unassign_of_a_member_the_record_does_not_list_writes_nothing(records):
    fake = Bao(records)
    assert member_swarms.unassign(_bao(fake), SIGNER, "m1") is False
    assert fake.written == []
    assert fake.records == records


def test_unassign_rereads_the_record_and_reports_nothing_dropped_when_a_concurrent_write_removed_the_member():
    fake = Bao({SIGNER: {"member_swarms": {"m1": ["rig"]}}})
    plain = fake.__call__
    raced = []

    def racing(request, timeout=None):
        if request.get_method() != "GET" and not raced:
            raced.append(True)
            fake.records[SIGNER] = {"member_swarms": {"m2": ["rig"]}}
            fake.versions[SIGNER] += 1
            raise http_error(request.full_url, 400, b'{"errors": ["check-and-set parameter did not match"]}')
        return plain(request, timeout)

    assert member_swarms.unassign(openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, racing), SIGNER, "m1") is False
    assert fake.records[SIGNER] == {"member_swarms": {"m2": ["rig"]}}
    assert fake.written == []


def test_unassign_reports_an_openbao_failure_as_a_hive_error():
    fake = Bao({SIGNER: {"member_swarms": {"m1": ["rig"]}}}, fail_writes=True)
    with pytest.raises(auth.HiveError) as error:
        member_swarms.unassign(_bao(fake), SIGNER, "m1")
    assert str(error.value) == "OpenBao HTTP 503: sealed"


def _unlisting(dry_run: bool = False) -> remove.Plan:
    return remove.Plan("m1", "anton-9", "k8s/agentihooks-hive-anton-9", signer_path=SIGNER, dry_run=dry_run)


def _signer_step(bao: openbao_kv.OpenBao | None, plan: remove.Plan) -> list[str]:
    return dict(remove.STEPS)["signer"](cast("RedisStore", None), bao, plan, remove.Host())


def test_remove_after_create_leaves_the_signer_record_without_the_hive_and_a_second_remove_still_passes():
    fake = Bao({SIGNER: {"account_seed": "kept", "member_swarms": {"m2": ["rig"]}}})
    bao = _bao(fake)
    member_swarms.assign(bao, SIGNER, ["m1"], ("rig",))
    assert _signer_step(bao, _unlisting()) == [f"unlisted m1 from the hub signer record {SIGNER}"]
    assert fake.records[SIGNER] == {"account_seed": "kept", "member_swarms": {"m2": ["rig"]}}
    assert _signer_step(bao, _unlisting()) == [f"the hub signer record {SIGNER} lists no member swarms for m1"]
    assert fake.written == [SIGNER, SIGNER]


def test_hive_remove_after_create_unlists_the_hive_and_a_second_hive_remove_still_passes(monkeypatch):
    for name in ("drain", "revoke", "unregister", "unmanifest", "unbank"):
        monkeypatch.setattr(remove, name, lambda *args: [])
    monkeypatch.setattr(remove.machine, "forget", lambda *args: [])
    monkeypatch.setattr(remove.machine, "targets", lambda run: {})
    fake = Bao({SIGNER: {"account_seed": "kept", "member_swarms": {"m2": ["rig"]}}})
    bao = _bao(fake)
    member_swarms.assign(bao, SIGNER, ["m1"], ("rig",))
    store = cast("RedisStore", SimpleNamespace(redis=None))
    host = "host: herdr holds no machine anton-9, so there is no SSH route to stop its services on"
    assert remove.remove(store, bao, _unlisting(), remove.Host()) == [
        host,
        f"signer: unlisted m1 from the hub signer record {SIGNER}",
    ]
    assert fake.records[SIGNER] == {"account_seed": "kept", "member_swarms": {"m2": ["rig"]}}
    assert remove.remove(store, bao, _unlisting(), remove.Host()) == [
        host,
        f"signer: the hub signer record {SIGNER} lists no member swarms for m1",
    ]
    assert fake.written == [SIGNER, SIGNER]


def test_remove_writes_nothing_on_a_dry_run_or_without_a_hub_signer_path_and_says_which():
    fake = Bao({SIGNER: {"member_swarms": {"m1": ["rig"]}}})
    assert _signer_step(_bao(fake), _unlisting(dry_run=True)) == [
        f"would unlist m1 from the hub signer record {SIGNER}"
    ]
    unset = remove.Plan("m1", "anton-9", "k8s/agentihooks-hive-anton-9")
    assert _signer_step(None, unset) == [
        "AGENTIHOOKS_NATS_SIGNER names no hub signer record, so no member swarms entry to unlist"
    ]
    assert fake.written == []


def test_remove_without_an_openbao_client_names_the_hive_and_the_signer_record():
    with pytest.raises(auth.HiveError) as error:
        _signer_step(None, _unlisting())
    assert str(error.value) == f"no OpenBao client to unlist m1 from {SIGNER}"


def test_the_remove_command_unlists_the_hub_signer_record_create_lists(
    admin: "Redis",
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli, "_signer", lambda: None)
    monkeypatch.setenv(openbao_kv.URL_ENV, BAO_URL)
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, BAO_TOKEN)
    monkeypatch.setenv(nats_grant.SIGNER_ENV, SIGNER)
    seen = []
    monkeypatch.setattr(remove, "remove", lambda store, bao, plan, host: seen.append(plan) or [])
    assert cli.main(["remove", "m1", "--label", "anton-9"]) == 0
    assert seen == [
        remove.Plan("m1", "anton-9", "k8s/agentihooks-hive-anton-9", signer_path=SIGNER, sync=member_swarms.SYNC_TARGET)
    ]


def test_remove_unlists_the_signer_record_right_after_it_revokes_the_member():
    assert [title for title, _ in remove.STEPS] == [
        "drain",
        "host",
        "member",
        "signer",
        "herdr",
        "registry",
        "manifests",
        "openbao",
    ]


def test_assign_rereads_the_record_after_a_concurrent_write():
    fake = Bao({SIGNER: {"member_swarms": {}}})
    plain = fake.__call__
    raced = []

    def racing(request, timeout=None):
        if request.get_method() != "GET" and not raced:
            raced.append(True)
            fake.records[SIGNER] = {"member_swarms": {"m1": ["other"]}}
            fake.versions[SIGNER] += 1
            raise http_error(request.full_url, 400, b'{"errors": ["check-and-set parameter did not match"]}')
        return plain(request, timeout)

    assert member_swarms.assign(openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, racing), SIGNER, ["m1", "m2"], ("rig",)) == [
        "m2"
    ]
    assert fake.records[SIGNER]["member_swarms"] == {"m1": ["other"], "m2": ["rig"]}


def test_backfill_lists_every_joined_member_from_the_hive_list(admin):
    first, second = (auth.mint(admin, name, PUBLIC)["id"] for name in ("h1", "h2"))
    fake = Bao({SIGNER: {"member_swarms": {first: ["rig"]}}})
    outcome = member_swarms.backfill(admin, _bao(fake), SIGNER, ["rig"])
    assert outcome == f"OpenBao secret/{SIGNER}: wrote member_swarms for {second}"
    assert fake.records[SIGNER]["member_swarms"] == {first: ["rig"], second: ["rig"]}
    writes = list(fake.written)
    assert member_swarms.backfill(admin, _bao(fake), SIGNER, ["rig"]) == (
        f"OpenBao secret/{SIGNER}: wrote member_swarms for no member"
    )
    assert fake.written == writes


def test_backfill_with_no_member_still_turns_scoping_on():
    import fakeredis

    fake = Bao({SIGNER: {"account_seed": "kept"}})
    redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    member_swarms.backfill(redis, _bao(fake), SIGNER, ["rig"])
    assert fake.records[SIGNER] == {"account_seed": "kept", "member_swarms": {}}


def test_listing_reports_an_openbao_failure_as_a_hive_error():
    def sealed(request, timeout=None):
        raise http_error(request.full_url, 503, b'{"errors": ["sealed"]}')

    with pytest.raises(auth.HiveError) as error:
        member_swarms.listing(openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, sealed), SIGNER)
    assert str(error.value) == "OpenBao HTTP 503: sealed"


def _scoped_line(fake):
    return [line for line in fake.records[RECORD]["credential"].splitlines() if line.startswith("AGENTIHOOKS_BUS_S")]


def test_invite_lists_the_new_member_in_a_backfilled_signer_record_and_marks_the_invite_scoped(admin):
    fake = Bao({SIGNER: {"account_seed": "kept", "member_swarms": {"m0": ["old"]}}})
    request = invite.Request("hive-ab23", RECORD, url=URL, redis_url=PUBLIC, signer_path=SIGNER, swarms=("rig",))
    invite.invite(admin, _bao(fake), request, PUBLIC)
    (member,) = auth_members(admin)
    assert fake.records[SIGNER] == {"account_seed": "kept", "member_swarms": {"m0": ["old"], member: ["rig"]}}
    assert _scoped_line(fake) == ["AGENTIHOOKS_BUS_SCOPED=1"]


def _bus_lines(fake: Bao) -> list[str]:
    lines = fake.records[RECORD]["credential"].splitlines()
    return [line for line in lines if line.startswith(("AGENTIHOOKS_BUS=", "AGENTIHOOKS_BUS_URL="))]


def test_invite_carries_the_published_bus_address_of_the_signer_record_when_no_address_is_given(admin: "Redis") -> None:
    fake = Bao({SIGNER: {"url": "tls://bus.example.test:4222", "member_swarms": {}}})
    request = invite.Request("hive-ab23", RECORD, url=URL, redis_url=PUBLIC, signer_path=SIGNER, swarms=("rig",))
    invite.invite(admin, _bao(fake), request, PUBLIC)
    assert _bus_lines(fake) == ["AGENTIHOOKS_BUS=nats", "AGENTIHOOKS_BUS_URL=tls://bus.example.test:4222"]


def test_an_explicit_bus_address_wins_over_the_signer_record(admin: "Redis") -> None:
    fake = Bao({SIGNER: {"url": "tls://bus.example.test:4222", "member_swarms": {}}})
    request = invite.Request(
        "hive-ab23", RECORD, url=URL, redis_url=PUBLIC, bus_url="nats://flag.example.test:4222", signer_path=SIGNER
    )
    invite.invite(admin, _bao(fake), request, PUBLIC)
    assert _bus_lines(fake) == ["AGENTIHOOKS_BUS=nats", "AGENTIHOOKS_BUS_URL=nats://flag.example.test:4222"]


def test_an_unreadable_signer_record_refuses_the_invite_before_any_member_is_minted(admin: "Redis") -> None:
    fake = Bao()

    def sealed_signer(request: urllib.request.Request, timeout: float | None = None) -> io.BytesIO:
        if request.full_url.endswith(SIGNER):
            raise http_error(request.full_url, 503, b'{"errors": ["sealed"]}')
        return fake(request, timeout)

    request = invite.Request("hive-ab23", RECORD, url=URL, redis_url=PUBLIC, signer_path=SIGNER)
    with pytest.raises(auth.HiveError) as refused:
        invite.invite(admin, openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, sealed_signer), request, PUBLIC)
    assert str(refused.value) == "OpenBao HTTP 503: sealed"
    assert auth_members(admin) == []
    assert RECORD not in fake.records


@pytest.mark.feature("hive-mint-refuses-unscoped-signer")
def test_invite_against_a_signer_record_without_member_swarms_is_refused_before_minting(admin: "Redis") -> None:
    fake = Bao({SIGNER: {"account_seed": "kept"}})
    request = invite.Request("hive-ab23", RECORD, url=URL, redis_url=PUBLIC, signer_path=SIGNER, swarms=("rig",))
    with pytest.raises(auth.HiveError) as refused:
        invite.invite(admin, _bao(fake), request, PUBLIC)
    assert str(refused.value) == (
        f"the hub signer record {SIGNER} has no member_swarms field, so the hub scopes no member and mints no bus "
        "credential; run agentihooks hive scope on the hub first"
    )
    assert fake.records[SIGNER] == {"account_seed": "kept"}
    assert RECORD not in fake.records
    assert auth_members(admin) == []


def test_invite_without_a_signer_record_leaves_member_swarms_alone(admin):
    fake = Bao({SIGNER: {"account_seed": "kept", "member_swarms": {}}})
    invite.invite(admin, _bao(fake), invite.Request("hive-ab23", RECORD, url=URL, redis_url=PUBLIC), PUBLIC)
    assert fake.records[SIGNER] == {"account_seed": "kept", "member_swarms": {}}
    assert _scoped_line(fake) == []


def test_an_invite_whose_member_swarms_write_fails_revokes_the_new_member(admin):
    fake = Bao({SIGNER: {"member_swarms": {}}})
    request = invite.Request("hive-ab23", RECORD, url=URL, redis_url=PUBLIC, signer_path=SIGNER, swarms=("bad.name",))
    with pytest.raises(auth.HiveError) as error:
        invite.invite(admin, _bao(fake), request, PUBLIC)
    assert str(error.value).startswith("member_swarms contains an invalid swarm name")
    assert auth_members(admin) == []
    assert fake.records[SIGNER] == {"member_swarms": {}}


def auth_members(admin):
    return sorted(auth.members(admin))


def test_the_hive_endpoint_checks_membership_before_rotating_the_redis_password(admin):
    member = auth.mint(admin, "h1", PUBLIC)
    before = _password(admin, member["id"])
    with pytest.raises(auth.HiveError) as error:
        server._grant("refresh", admin, member["ledger_credential"], PUBLIC, _signer({"other": ("rig",)}))
    assert str(error.value) == (
        f"the hub record lists no member swarms for hive member {member['id']}; it mints no unscoped bus credential"
    )
    assert _password(admin, member["id"]) == before


def test_a_listed_member_still_rotates_and_gets_a_scoped_credential(admin):
    member = auth.mint(admin, "h1", PUBLIC)
    before = _password(admin, member["id"])
    grant = server._grant("refresh", admin, member["ledger_credential"], PUBLIC, _signer({member["id"]: ("rig",)}))
    assert grant["bus_scoped"] is True
    assert grant["id"] == member["id"]
    assert _password(admin, member["id"]) != before
    password = urllib.parse.urlsplit(grant["redis_url"]).password
    assert [hashlib.sha256(password.encode()).hexdigest()] == _password(admin, member["id"])


def test_an_unknown_credential_is_left_to_the_refresh_refusal(admin):
    with pytest.raises(auth.HiveError) as error:
        server._grant("refresh", admin, "unknown", PUBLIC, _signer({}))
    assert str(error.value) == "the ledger credential belongs to no hive member"


def test_the_member_lookup_reports_a_redis_failure(admin, monkeypatch):
    from redis.exceptions import ConnectionError as Unreachable

    def refuse(*args):
        raise Unreachable("down")

    monkeypatch.setattr(admin, "get", refuse)
    with pytest.raises(auth.HiveError) as error:
        auth.member_of(admin, "credential")
    assert str(error.value) == "Redis refused the member lookup (down)"
    assert isinstance(error.value.__cause__, Unreachable)


def test_the_hive_endpoint_reloads_its_signer_on_each_request(admin):
    member = auth.mint(admin, "h1", PUBLIC)
    loads = []

    def load():
        loads.append(True)
        return _signer({member["id"]: ("rig",)})

    from tests.hive.test_nats_grant import _refresh

    assert _refresh(admin, load, member["ledger_credential"])["bus_scoped"] is True
    assert _refresh(admin, load, member["ledger_credential"])["bus_scoped"] is True
    assert len(loads) == 2


def test_hive_scope_backfills_from_the_cli(monkeypatch, capsys):
    seen = []
    monkeypatch.setenv(openbao_kv.URL_ENV, BAO_URL)
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, BAO_TOKEN)
    monkeypatch.setenv(nats_grant.SIGNER_ENV, SIGNER)
    monkeypatch.setattr(cli, "redis_client", lambda: "redis")
    monkeypatch.setattr(member_swarms, "backfill", lambda *args, **kwargs: seen.append(args) or "wrote")
    assert cli.main(["scope", "--swarm", "rig", "--swarm", "second"]) == 0
    ((redis, bao, path, named),) = seen
    assert (redis, bao.url, bao.token, path, named) == ("redis", BAO_URL, BAO_TOKEN, SIGNER, ["rig", "second"])
    assert capsys.readouterr().out == "wrote\n"


def test_hive_scope_refuses_without_a_signer_record(monkeypatch, capsys):
    monkeypatch.setenv(openbao_kv.URL_ENV, BAO_URL)
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, BAO_TOKEN)
    monkeypatch.delenv(nats_grant.SIGNER_ENV, raising=False)
    assert cli.main(["scope"]) == 1
    assert capsys.readouterr().err == (
        "hive scope refused: OPENBAO_URL, OPENBAO_TOKEN and AGENTIHOOKS_NATS_SIGNER naming an OpenBao record "
        "under agentihooks/hub/ must all be set to list member swarms\n"
    )


def test_the_cli_invite_names_the_signer_record_and_its_swarms(monkeypatch, admin):
    seen = []
    admin.sadd(f"{SWARMS}:index", "rig")
    monkeypatch.setenv(openbao_kv.URL_ENV, BAO_URL)
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, BAO_TOKEN)
    monkeypatch.setenv(nats_grant.SIGNER_ENV, SIGNER)
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr("scripts.swarm.store.redis_url", lambda environ: PUBLIC)
    monkeypatch.setattr(invite, "invite", lambda *args: seen.append(args) or "invited")
    assert cli.main(["invite", "hive-ab23", "--url", URL]) == 0
    assert cli.main(["invite", "hive-ab23", "--url", URL, "--swarm", "named"]) == 0
    assert [(args[2].signer_path, args[2].swarms) for args in seen] == [(SIGNER, ("rig",)), (SIGNER, ("named",))]


def test_the_cli_invite_with_a_file_signer_stays_unscoped(admin, monkeypatch):
    seen = []
    monkeypatch.setenv(openbao_kv.URL_ENV, BAO_URL)
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, BAO_TOKEN)
    monkeypatch.setenv(nats_grant.SIGNER_ENV, "file:/run/signer")
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr("scripts.swarm.store.redis_url", lambda environ: PUBLIC)
    monkeypatch.setattr(invite, "invite", lambda *args: seen.append(args) or "invited")
    assert cli.main(["invite", "hive-ab23", "--url", URL]) == 0
    assert [(args[2].signer_path, args[2].swarms) for args in seen] == [(None, ())]


def test_the_scope_parser_names_its_command_and_swarm_flag():
    sub = next(action for action in cli._parser()._actions if action.dest == "command")
    helps = {choice.dest: choice.help for choice in sub._choices_actions}
    assert helps["scope"] == "List member swarms in the hub NATS signer record for every unlisted member"
    assert [
        (action.option_strings, action.dest, action.default, action.help)
        for action in sub.choices["scope"]._actions[1:]
    ] == [(["--swarm"], "swarm", [], "swarm to list; every swarm if omitted")]
    assert cli._parser().parse_args(["scope"]).swarm == []


def test_backfill_without_named_swarms_lists_every_swarm_for_each_member(admin):
    admin.sadd(f"{SWARMS}:index", "rig", "alpha")
    first, second = sorted(auth.mint(admin, name, PUBLIC)["id"] for name in ("h1", "h2"))
    fake = Bao({SIGNER: {}})
    outcome = member_swarms.backfill(admin, _bao(fake), SIGNER, [])
    assert outcome == f"OpenBao secret/{SIGNER}: wrote member_swarms for {first}, {second}"
    assert fake.records[SIGNER]["member_swarms"] == {first: ["alpha", "rig"], second: ["alpha", "rig"]}


def test_update_writes_with_the_read_version_as_its_check_and_set():
    bodies = []
    fake = Bao({SIGNER: {"kept": "1"}})
    plain = fake.__call__

    def recording(request, timeout=None):
        if request.get_method() != "GET":
            bodies.append(json.loads(request.data))
        return plain(request, timeout)

    total = openbao_kv.update(openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, recording), SIGNER, lambda record: {"new": "2"})
    assert total == 2
    assert bodies == [{"options": {"cas": 1}, "data": {"kept": "1", "new": "2"}}]


def test_update_gives_up_after_its_retries_with_the_last_conflict():
    attempts = []

    def conflicting(request, timeout=None):
        if request.get_method() == "GET":
            body = {"data": {"data": {}, "metadata": {"version": 3}}}
            return io.BytesIO(json.dumps(body).encode())
        attempts.append(True)
        raise http_error(request.full_url, 400, b'{"errors": ["check-and-set parameter did not match"]}')

    with pytest.raises(openbao_kv.OpenBaoError) as error:
        openbao_kv.update(openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, conflicting), SIGNER, lambda record: {"new": "2"})
    assert error.value.conflict
    assert len(attempts) == openbao_kv.CAS_RETRIES + 1
