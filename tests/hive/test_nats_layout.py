"""Members and services with NATS accounts of their own: what the layout says, what is signed and who moves."""

import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import openbao_kv
from scripts.events import nkey
from scripts.hive import auth, cli, member_swarms, nats_grant, nats_layout, nats_trust, root_bus
from scripts.hive.nats_layout import FIELD
from tests.hive.test_nats_trust import URL, USERS
from tests.hive.test_nats_trust import admin as admin
from tests.hive.test_nats_trust import bao as bao

pytestmark = pytest.mark.unit

LAYOUT: list[dict[str, Any]] = [
    {
        "name": "MEMBERS",
        "api": "JS.swarm.API",
        "members": True,
        "services": [
            "$JS.API.STREAM.INFO.*",
            "$JS.API.STREAM.MSG.GET.*",
            "$JS.API.DIRECT.GET.KV_swarm-records",
            "$JS.API.CONSUMER.INFO.*.*",
            "$JS.API.CONSUMER.MSG.NEXT.*.*",
            "$JS.ACK.>",
            "$KV.swarm-records.>",
            *(f"$KV.{bucket}.>" for bucket in nats_grant.MEMBER_FLEET_BUCKETS),
            "swarm.>",
            "slots.*.*",
            "exits.*.*",
            "grants.*.*",
            "agentihooks.bell.*",
        ],
        "streams": ["agentihooks.bell.*"],
    },
    {
        "name": "WEBHOOK",
        "api": "JS.swarm.API",
        "services": ["swarm.*.events.pull.opened", "$JS.API.STREAM.INFO.*", "$KV.hub-github.>"],
        "streams": [],
    },
]
WEBHOOK = {
    "user": "swarm-github-webhook",
    "openbao": "k8s/webhook",
    "account": "WEBHOOK",
    "permissions": {"publish": ["JS.swarm.API.STREAM.INFO.*"]},
}
MEMBER = "m1"


def _signer(moved: tuple[str, ...] = (), listed: list[dict[str, Any]] | None = LAYOUT) -> nats_grant.Signer:
    operator, account = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    accounts = None if listed is None else nats_layout.parse(listed)
    swarms = {MEMBER: ("rig",)}
    return nats_grant.Signer(operator, account, "system", URL, operator.public, swarms, accounts, frozenset(moved))


def _names(subject: str) -> list[str]:
    """What a login of a listed account calls a subject of the swarm account."""
    if subject.startswith("$KV."):
        return [subject, f"JS.swarm.API.{subject}"]
    return [subject.replace("$JS.API.", "JS.swarm.API.")]


def _signed(creds: str) -> dict[str, Any]:
    """A login's claims without what differs between two signings of the same."""
    return {**nkey.claims(nkey.parse_creds(creds)[0]), "jti": "", "iat": 0}


def _users_file(tmp_path: Path, **more: Any) -> Path:
    path = tmp_path / "users.yaml"
    path.write_text(yaml.safe_dump({"users": [USERS[0], WEBHOOK], **more}))
    return path


@pytest.mark.parametrize(
    ("change", "said"),
    [
        ({"name": "SWARM"}, "'SWARM' is no name for one"),
        ({"name": "members"}, "'members' is no name for one"),
        ({"api": "$JS.API"}, "api of MEMBERS must name subjects"),
        ({"api": "JS.*.API"}, "api of MEMBERS must name subjects"),
        ({"members": "yes"}, "members of MEMBERS must be true or false"),
        ({"services": "swarm.>"}, "services of MEMBERS must be a list of subjects"),
        ({"services": ["swarm..x"]}, "services of MEMBERS must be a list of subjects"),
        ({"services": ["swarm.>", "swarm.*.events"]}, "swarm.> and swarm.*.events in services of MEMBERS overlap"),
        ({"streams": ["a.*.c", "a.b.*"]}, r"a.\*.c and a.b.\* in streams of MEMBERS overlap"),
        ({"stores": 1}, "unknown fields stores"),
    ],
)
@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_layout_that_cannot_be_signed_is_refused_by_name(change: dict[str, Any], said: str) -> None:
    with pytest.raises(auth.HiveError, match=said):
        nats_layout.parse([{**LAYOUT[0], **change}])


@pytest.mark.parametrize(
    ("value", "said"),
    [
        ({"MEMBERS": {}}, "they must be a list"),
        (["MEMBERS"], "each must be a mapping"),
        ([LAYOUT[1], LAYOUT[1]], "two have one name"),
        ([LAYOUT[0], {**LAYOUT[0], "name": "OTHERS"}], "more than one is for members"),
    ],
)
@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_list_of_accounts_that_contradicts_itself_is_refused(value: Any, said: str) -> None:
    with pytest.raises(auth.HiveError, match=said):
        nats_layout.parse(value)


@pytest.mark.feature("nats-accounts-of-their-own")
def test_an_account_is_written_into_the_signer_record_as_it_is_listed() -> None:
    accounts = nats_layout.parse(LAYOUT)
    assert [one.record() for one in accounts] == LAYOUT
    assert nats_layout.parse(json.loads(json.dumps([one.record() for one in accounts]))) == accounts


@pytest.mark.feature("nats-accounts-of-their-own")
def test_subjects_that_only_look_alike_do_not_overlap() -> None:
    nats_layout.parse([{**LAYOUT[0], "services": ["a", "a.*", "a.*.b", "a.*.c.>", "b.*"]}])


@pytest.mark.feature("nats-accounts-of-their-own")
def test_the_swarm_account_offers_each_subject_once_and_the_others_take_it_under_their_own_name() -> None:
    operator, swarm = nkey.create(nkey.OPERATOR), nkey.create(nkey.ACCOUNT)
    accounts = nats_layout.parse(LAYOUT)
    signed = nats_grant.account_jwts(operator, swarm, {"U1": 5}, accounts)
    claims = [nkey.claims(jwt) for jwt in signed.values()]

    assert [one["name"] for one in claims] == ["SWARM", "MEMBERS", "WEBHOOK"]
    assert [one["sub"] for one in claims] == [*signed] == [swarm.public, *(one.pair(swarm).public for one in accounts)]
    assert {one["iss"] for one in claims} == {operator.public}
    offered, member, webhook = (one["nats"] for one in claims)
    services = [*LAYOUT[0]["services"], "$KV.hub-github.>"]
    assert offered["exports"] == [
        *({"name": one, "subject": one, "type": "service", "response_type": "Stream"} for one in services),
        {"name": "agentihooks.bell.*", "subject": "agentihooks.bell.*", "type": "stream"},
    ]
    assert "imports" not in offered and offered["limits"] == nats_grant.ACCOUNT_LIMITS
    for held, listed in ((member, LAYOUT[0]), (webhook, LAYOUT[1])):
        assert "exports" not in held
        assert not {"mem_storage", "disk_storage", "streams", "consumer"} & held["limits"].keys()
        assert held["imports"] == [
            {"name": here, "subject": one, "account": swarm.public, "local_subject": here, "type": kind}
            for kind, field in (("service", "services"), ("stream", "streams"))
            for one in listed[field]
            for here in _names(one)
        ]
    assert [one["nats"]["revocations"] for one in claims] == [{"U1": 5}] * 3


@pytest.mark.feature("nats-accounts-of-their-own")
def test_without_a_layout_every_account_and_login_is_signed_as_before() -> None:
    signer = _signer(listed=None)
    [(public, jwt)] = nats_grant.account_jwts(signer.operator, signer.account, {}, None).items()
    plain = nkey.claims(nats_grant.account_jwt(signer.operator, signer.account, {}))
    assert public == signer.account.public
    assert {**nkey.claims(jwt), "jti": "", "iat": 0} == {**plain, "jti": "", "iat": 0}
    assert [*plain["nats"]] == ["type", "version", "limits", "default_permissions"]
    for moved in (signer, replace(signer, moved=frozenset({MEMBER}))):
        login = _signed(nats_grant.mint(moved, MEMBER))
        user = nats_grant.member_user(signer, MEMBER)
        assert (login["iss"], login["sub"]) == (signer.account.public, user.public)
        assert login["nats"] == nats_grant.member_claims(user.public, ("rig",), member=MEMBER)


@pytest.mark.feature("nats-accounts-of-their-own")
@pytest.mark.parametrize("master", [False, True])
def test_a_moved_member_keeps_its_rights_under_the_names_of_its_account(master: bool) -> None:
    signer = _signer((MEMBER,))
    accounts = nats_layout.parse(LAYOUT)
    account = accounts[0].pair(signer.account)
    user = nkey.derive(account, nkey.USER, MEMBER)
    login = _signed(nats_grant.mint(signer, MEMBER, master))

    assert (login["iss"], login["sub"], login["name"]) == (account.public, user.public, "hive-m1")
    held = login["nats"]
    before = nats_grant.member_claims(user.public, ("rig",), member=MEMBER, master=master)
    left_out = ("$JS.API.CONSUMER.CREATE", "$JS.API.STREAM.CREATE", "$JS.FC.")
    kept = [one for one in before["pub"]["allow"] if not one.startswith(left_out)]
    assert kept.count("$JS.API.DIRECT.GET.KV_swarm-records") == 1
    records = "$KV.swarm-records."
    assert held["pub"]["allow"] == [
        here for one in kept for here in ([one] if one.startswith(records) else _names(one))
    ]
    assert any(one.startswith(records) for one in kept) and "JS.swarm.API.$KV.hives" in " ".join(held["pub"]["allow"])
    assert (held["pub"]["deny"], held["sub"]) == (before["pub"]["deny"], before["sub"])
    assert held["tags"] == ["api:JS.swarm.API"]
    assert not [one for one in held["pub"]["allow"] if one.startswith("$JS.API.") or "CREATE" in one]
    assert not [one for one in kept if not any(nats_layout.covers(wide, one) for wide in accounts[0].services)]
    assert ("$KV.names.>" in kept, any("hive-credentials" in one for one in kept)) == (master, False)


@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_denied_key_value_write_is_denied_under_both_names() -> None:
    [account, _] = nats_layout.parse(LAYOUT)
    claims = {"pub": {"allow": ["$KV.names.>"], "deny": ["$KV.names.x", "swarm.x"]}, "sub": {}}
    assert nats_layout.moved_claims(claims, account)["pub"] == {
        "allow": ["$KV.names.>", "JS.swarm.API.$KV.names.>"],
        "deny": ["$KV.names.x", "JS.swarm.API.$KV.names.x", "swarm.x"],
    }


@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_moved_master_of_three_swarms_gets_a_login_the_server_takes() -> None:
    signer = replace(_signer((MEMBER,)), member_swarms={MEMBER: ("a" * 9, "b" * 16, "c" * 32)})
    assert len(nats_grant.mint(signer, MEMBER, master=True)) < root_bus.CONTROL_LINE - root_bus.CONNECT_ROOM


@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_moved_member_of_no_swarm_may_publish_nothing() -> None:
    signer = replace(_signer((MEMBER,)), member_swarms={MEMBER: ()})
    held = _signed(nats_grant.mint(signer, MEMBER))["nats"]
    assert "DIRECT" not in json.dumps(held)


@pytest.mark.parametrize("master", [False, True])
@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_state_admin_stays_in_the_swarm_account(master: bool) -> None:
    signer = _signer((MEMBER,))
    login = _signed(nats_grant.mint(signer, MEMBER, master, state_admin=True))
    assert login["iss"] == signer.account.public
    assert "tags" not in login["nats"]


@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_member_that_is_not_moved_sees_nothing_of_the_layout() -> None:
    plain = _signer(listed=None)
    listed = replace(plain, accounts=nats_layout.parse(LAYOUT))
    assert _signed(nats_grant.mint(listed, MEMBER)) == _signed(nats_grant.mint(plain, MEMBER))


@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_stored_root_login_is_stale_once_its_account_changes(tmp_path: Path) -> None:
    signer = _signer()
    root_bus.write(tmp_path, signer, MEMBER)
    assert root_bus.stale(tmp_path, signer, MEMBER) is False
    moved = replace(signer, moved=frozenset({MEMBER}))
    assert root_bus.stale(tmp_path, moved, MEMBER) is True
    root_bus.write(tmp_path, moved, MEMBER)
    assert root_bus.stale(tmp_path, moved, MEMBER) is False


@pytest.mark.feature("nats-accounts-of-their-own")
def test_the_signer_reads_the_layout_and_the_moved_members_from_a_file_or_a_record(tmp_path: Path) -> None:
    signer = _signer()
    record = {
        "operator_seed": signer.operator.seed,
        "account_seed": signer.account.seed,
        "system_credentials": "system",
        "url": URL,
        "member_swarms": {MEMBER: ["rig"]},
        FIELD: LAYOUT,
        "moved_members": [MEMBER],
    }
    for name, value in record.items():
        (tmp_path / name).write_text(value if isinstance(value, str) else json.dumps(value))
    environ = {nats_grant.SIGNER_ENV: f"file:{tmp_path}", nats_grant.TRUSTED_OPERATOR_ENV: signer.operator.public}
    expected = replace(signer, moved=frozenset({MEMBER}))
    assert nats_grant.from_environ(environ) == expected
    assert nats_grant.signer_of(record, signer.operator.public) == expected
    (tmp_path / "moved_members").write_text('"m1"')
    with pytest.raises(auth.HiveError, match="moved_members must be a list of member ids"):
        nats_grant.from_environ(environ)


class Record:
    """The hub signer record in memory, with the update openbao_kv makes of it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **held: Any) -> None:
        self.held, self.writes = held, 0

        def update(_: Any, path: str, change: Any) -> int:
            assert path == nats_trust.SIGNER_PATH
            if entries := dict(change(dict(self.held))):
                self.held |= entries
                self.writes += 1
            return len(self.held)

        monkeypatch.setattr(openbao_kv, "update", update)


def _hub(monkeypatch: pytest.MonkeyPatch, path: str = nats_trust.SIGNER_PATH) -> None:
    monkeypatch.setenv(openbao_kv.URL_ENV, "https://bao.example")
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, "t")
    monkeypatch.setenv(nats_grant.SIGNER_ENV, path)
    monkeypatch.setenv(member_swarms.SYNC_ENV, "")


@pytest.mark.feature("nats-accounts-of-their-own")
def test_the_hub_moves_a_member_and_moves_it_back(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _hub(monkeypatch)
    record = Record(monkeypatch, member_swarms={MEMBER: ["rig"], "m2": ["rig"]}, accounts=LAYOUT)

    assert [cli.main(["move", name]) for name in (MEMBER, "m2", MEMBER)] == [0, 0, 0]
    assert (record.held["moved_members"], record.writes) == ([MEMBER, "m2"], 2)
    assert [cli.main(["move", MEMBER, "--back"]) for _ in range(2)] == [0, 0]
    assert (record.held["moved_members"], record.writes) == (["m2"], 3)
    assert capsys.readouterr().out.splitlines() == [
        "hive member m1 is signed into the members account from its next refresh on",
        "hive member m2 is signed into the members account from its next refresh on",
        "hive member m1 is already signed into the members account",
        "hive member m1 is signed into the swarm account from its next refresh on",
        "hive member m1 is already signed into the swarm account",
    ]


@pytest.mark.parametrize(
    ("held", "said"),
    [
        ({"accounts": LAYOUT}, "lists no swarms for hive member m1"),
        ({"member_swarms": {MEMBER: ["rig"]}}, "lists no NATS account for members"),
        ({"member_swarms": {MEMBER: ["rig"]}, "accounts": LAYOUT[1:]}, "lists no NATS account for members"),
    ],
)
@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_member_is_not_moved_where_the_hub_could_not_sign_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], held: dict[str, Any], said: str
) -> None:
    _hub(monkeypatch)
    record = Record(monkeypatch, **held)
    assert cli.main(["move", MEMBER]) == 1
    assert said in capsys.readouterr().err
    assert record.writes == 0


@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_move_names_a_record_it_cannot_write(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_: Any) -> int:
        raise openbao_kv.OpenBaoError(503, "sealed")

    _hub(monkeypatch)
    monkeypatch.setattr(openbao_kv, "update", broken)
    assert cli.main(["move", MEMBER]) == 1
    assert "sealed" in capsys.readouterr().err
    _hub(monkeypatch, "file:/run/signer")
    assert cli.main(["move", MEMBER]) == 1
    assert "must all be set" in capsys.readouterr().err


@pytest.mark.feature("nats-accounts-of-their-own")
def test_the_users_file_names_accounts_and_the_users_that_moved(tmp_path: Path) -> None:
    layout = nats_trust.load_layout(_users_file(tmp_path, accounts=LAYOUT, moved=["swarm-github-webhook"]))
    assert layout == nats_trust.Layout(nats_layout.parse(LAYOUT), ("swarm-github-webhook",))
    path = tmp_path / "plain.yaml"
    path.write_text(yaml.safe_dump({"users": USERS}))
    assert nats_trust.load_layout(path) == nats_trust.Layout()


@pytest.mark.parametrize(
    ("more", "said"),
    [
        ({}, "puts users in WEBHOOK, which it does not list"),
        ({"accounts": LAYOUT, "moved": "swarm-ledger"}, "moved in .* must list users that have an account"),
        ({"accounts": LAYOUT, "moved": ["swarm-controller"]}, "moved in .* must list users that have an account"),
    ],
)
@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_users_file_that_contradicts_its_accounts_is_refused(tmp_path: Path, more: dict[str, Any], said: str) -> None:
    with pytest.raises(auth.HiveError, match=said):
        nats_trust.load_layout(_users_file(tmp_path, **more))


def _trust(values: Mapping[str, Any]) -> dict[str, Any]:
    return values["config"]["merge"]["resolver_preload"]


@pytest.mark.feature("nats-accounts-of-their-own")
def test_a_signing_run_signs_users_into_their_accounts_and_keeps_the_layout_for_the_hub(
    bao: Any, admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, records = bao
    written: list[str] = []

    def call(_: Any, path: str, body: Any = None) -> dict[str, Any]:
        written.append(path)
        records[path] = body["data"]
        return {}

    monkeypatch.setattr(nats_grant, "push", lambda *_: pytest.fail("a signing run opens no NATS connection"))
    monkeypatch.setattr(openbao_kv, "_call", call)
    users, layout = [USERS[0], WEBHOOK], nats_trust.Layout(nats_layout.parse(LAYOUT), ("swarm-github-webhook",))
    values, lines = nats_trust.bootstrap(client, admin, users, URL, (), layout)
    record = records[nats_trust.SIGNER_PATH]
    swarm = nkey.from_seed(record["account_seed"])
    account = nats_layout.parse(LAYOUT)[1].pair(swarm)

    assert record[FIELD] == LAYOUT
    plain = _signed(records[USERS[0]["openbao"]]["credentials"])
    assert (plain["iss"], "tags" in plain["nats"]) == (swarm.public, False)
    moved = _signed(records["k8s/webhook"]["credentials"])
    assert (moved["iss"], moved["sub"]) == (account.public, nats_trust.service_user(account, WEBHOOK["user"]).public)
    assert moved["nats"]["pub"] == {"allow": ["JS.swarm.API.STREAM.INFO.*"]}
    assert moved["nats"]["tags"] == ["api:JS.swarm.API"]
    earlier = nats_trust.service_user(swarm, WEBHOOK["user"]).public
    names = [nkey.claims(jwt)["name"] for jwt in _trust(values).values()]
    assert names == ["SYS", "SWARM", "MEMBERS", "WEBHOOK"]
    for jwt in [*_trust(values).values()][1:]:
        assert [*nkey.claims(jwt)["nats"]["revocations"]] == [earlier]
    assert f"account WEBHOOK {account.public}" in lines
    assert f"swarm-github-webhook: revoked its earlier login {earlier} in the swarm account" in lines

    nats_trust.bootstrap(client, admin, users, URL, (), layout)
    assert written == [nats_trust.SIGNER_PATH]
    with pytest.raises(auth.HiveError, match="holds the NATS accounts MEMBERS, WEBHOOK, which the users file does not"):
        nats_trust.bootstrap(client, admin, USERS, URL)


@pytest.mark.feature("nats-accounts-of-their-own")
def test_the_hub_pushes_every_account_of_its_record_and_names_who_confirmed(
    admin: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pushed: list[str] = []

    def push(signer: nats_grant.Signer, jwt: str) -> list[str]:
        assert admin.exists(nats_grant.PUSHING)
        pushed.append(nkey.claims(jwt)["name"])
        return ["one", "two"]

    signers = [_signer(), _signer(listed=None), None]
    monkeypatch.setattr(nats_grant, "push", push)
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli, "_signer", lambda: signers.pop(0))
    assert [cli.main(["push-accounts"]) for _ in range(3)] == [0, 0, 1]
    said = capsys.readouterr()
    assert said.out.splitlines() == [
        *(f"{name}: confirmed by one, two" for name in ("SWARM", "MEMBERS", "WEBHOOK")),
        "the hub signer record lists no NATS accounts, so nothing was pushed",
    ]
    assert "names no signer here" in said.err
    assert pushed == ["SWARM", "MEMBERS", "WEBHOOK"]


@pytest.mark.feature("nats-accounts-of-their-own")
def test_the_controller_may_answer_a_request_from_another_account() -> None:
    assert "_R_.>" in nats_grant.controller_claims()["pub"]["allow"]
