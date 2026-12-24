import hashlib
import io
import json
import os
import socket
import ssl
import stat
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from scripts import openbao_kv
from scripts.hive import auth, cli, server
from scripts.swarm import expert_lineage, store
from scripts.swarm.keyspace import ROOT
from tests.codex_fakes import BAO_TOKEN, BAO_URL
from tests.swarm.test_merge_queue_priority import unlimited_admission as unlimited_admission

if TYPE_CHECKING:
    from redis import Redis

    from tests.hive.test_invite import TokenBao

PUBLIC = "redis://hive.example:6380/2"
COMPLETION_KEYS = (expert_lineage.LINEAGES, expert_lineage.ACTIVE, expert_lineage.PROOFS, expert_lineage.CLOSING)
STARTER_KEYS = (expert_lineage.SEQUENCE, expert_lineage.MISSIONS, expert_lineage.LAUNCHES)


@pytest.fixture
def redis_lib():
    import redis

    return redis


@pytest.fixture
def admin():
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


def test_a_minted_member_has_a_ledger_credential_and_a_redis_acl_user(admin, redis_lib):
    grant = auth.mint(admin, "laptop", PUBLIC)

    assert grant["name"] == "laptop"
    assert grant["redis_url"].startswith(f"redis://hive-{grant['id']}:")
    assert grant["redis_url"].endswith("@hive.example:6380/2")
    assert auth.ledger_member(admin, grant["ledger_credential"]) == grant["id"]
    assert grant["ledger_credential"] not in str({key: admin.dump(key) for key in admin.keys("*")})
    user = admin.acl_getuser(f"hive-{grant['id']}")
    assert f"~{ROOT}:hive:{grant['id']}" in user["keys"]
    assert admin.smembers(f"{ROOT}:hives") == {grant["id"]}
    assert user["channels"] == [f"&{ROOT}:*"]
    assert user["categories"] == ["+@all", "-@admin", "-@dangerous"]
    assert user["commands"] == []
    password = redis_lib.connection.parse_url(grant["redis_url"])["password"]
    assert user["passwords"] == [hashlib.sha256(password.encode()).hexdigest()]
    assert not auth.PREFIX.startswith(f"{ROOT}:")


def test_a_member_can_drop_task_lifts_from_either_worker_version(redis_lib):
    import fakeredis

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    grant = auth.mint(admin, "mixed-worker", PUBLIC)
    member = fakeredis.FakeRedis(
        server=server,
        decode_responses=True,
        username=f"hive-{grant['id']}",
        password=redis_lib.connection.parse_url(grant["redis_url"])["password"],
    )
    task_lifts = f"{ROOT}:swarm:proof:gate-lifts:tasks:t1"
    drops = f"{ROOT}:swarm:proof:gate-lift-drops"
    admin.hset(task_lifts, "subagents", "{}")

    assert member.delete(task_lifts) == 1
    assert admin.exists(task_lifts) == 0
    assert member.hset(drops, "t1", "100.000005") == 1
    assert admin.hget(drops, "t1") == "100.000005"


def test_the_member_user_reads_every_root_key_and_writes_only_its_granted_patterns() -> None:
    calls = []

    class Recorder:
        def acl_setuser(self, *args, **kwargs):
            calls.append((args, kwargs))

        def hget(self, *args):
            return None

        def acl_whoami(self):
            return "swarm"

        def acl_getuser(self, user):
            return {"keys": ["~*"]}

    auth._set_user(Recorder(), "m1", "pw")

    assert calls == [
        (
            ("hive-m1",),
            {
                "enabled": True,
                "reset": True,
                "hashed_passwords": [f"+{hashlib.sha256(b'pw').hexdigest()}"],
                "categories": ("+@all", "-@admin", "-@dangerous"),
                "keys": (
                    f"%R~{ROOT}:*",
                    f"~{ROOT}:hive:m1",
                    f"~{ROOT}:hive:m1:*",
                    f"~{ROOT}:swarm:state:hive-m1:*",
                    f"~{ROOT}:swarm:state:scheduler-m1:*",
                    f"~{ROOT}:swarm:*:agents",
                    f"~{ROOT}:swarm:*:hosts",
                    f"~{ROOT}:swarm:*:executions",
                    f"~{ROOT}:swarm:*:lease-cache",
                    f"~{ROOT}:swarm:state:fencing:*",
                    f"~{ROOT}:swarm:*:fence:*",
                    f"~{ROOT}:swarm:state:counters:*",
                    f"~{ROOT}:swarm:*:execution-publishing",
                    f"~{ROOT}:swarm:*:codex-transport",
                    f"~{ROOT}:swarm:*:codex-endpoints",
                    f"~{ROOT}:swarm:*:codex-openings",
                    f"~{ROOT}:swarm:*:codex-viewers",
                    f"~{ROOT}:swarm:*:launch-endings",
                    f"~{ROOT}:swarm:*:spawned",
                    f"~{ROOT}:swarm:*:identity-conflicts",
                    f"~{ROOT}:swarm:*:desired-routes",
                    f"~{ROOT}:swarm:*:state-since",
                    f"~{ROOT}:swarm:*:claim:*",
                    f"~{ROOT}:swarm:*:ready",
                    f"~{ROOT}:swarm:*:restart-causes",
                    f"~{ROOT}:swarm:*:transfers",
                    f"~{ROOT}:swarm:*:handoff:*",
                    f"~{ROOT}:swarm:*:handoff-seat:*",
                    f"~{ROOT}:swarm:*:handoff-envelope:*",
                    f"~{ROOT}:swarm:*:findings",
                    f"~{ROOT}:swarm:*:checks:*",
                    f"~{ROOT}:swarm:*:merge-stall",
                    f"~{ROOT}:swarm:*:merge-stall-notice",
                    f"~{ROOT}:swarm:*:queue-priority-active",
                    f"~{ROOT}:swarm:*:queue-priority-displaced",
                    f"~{ROOT}:swarm:*:merge-priority-order",
                    f"~{ROOT}:swarm:*:hive-placement-waits",
                    f"~{ROOT}:swarm:*:dev-red",
                    f"~{ROOT}:swarm:*:prerequisite-waits",
                    f"~{ROOT}:swarm:*:stage-covers",
                    f"~{ROOT}:swarm:*:gate-lifts:tasks:*",
                    f"~{ROOT}:swarm:*:gate-lift-drops",
                    f"~{ROOT}:swarm:*:expert-lineages",
                    f"~{ROOT}:swarm:*:expert-running",
                    f"~{ROOT}:swarm:*:expert-proofs",
                    f"~{ROOT}:swarm:*:expert-closing",
                    f"~{ROOT}:swarm:*:review:*",
                    f"~{ROOT}:swarm:*:review-tasks",
                    f"~{ROOT}:seat:*:recaps",
                    f"~{ROOT}:seat:*:learned",
                    f"~{ROOT}:seat-learned:*",
                    f"~{ROOT}:seat-of:*:exit",
                    f"~{ROOT}:instruction-register:*",
                ),
                "channels": (f"{ROOT}:*",),
            },
        )
    ]


@pytest.mark.parametrize(
    ("suffix", "writable"),
    [
        ("hive:m1:inbox:item:abc", True),
        ("hive:m1:swarm:proof:heartbeat:engineer@0001-0001", True),
        ("hive:m2:inbox:item:abc", False),
        ("hive:m2:swarm:proof:heartbeat:engineer@0001-0001", False),
        ("hive:m10:inbox:item:abc", False),
        ("inbox:item:abc", False),
        ("inbox:owner:master@proof", False),
        ("swarm:proof:heartbeat:engineer@0001-0001", False),
        ("swarm:proof:stop-blocks:engineer@0001-0001", False),
    ],
)
def test_a_member_writes_its_own_inbox_and_readings_and_no_other_members(suffix, writable):
    from fnmatch import fnmatchcase

    key = f"{ROOT}:{suffix}"

    patterns = [pattern[1:] for pattern in auth._acl_keys("m1") if pattern.startswith("~")]

    assert any(fnmatchcase(key, pattern) for pattern in patterns) is writable
    assert any(fnmatchcase(key, pattern[3:]) for pattern in auth._acl_keys("m1") if pattern.startswith("%R~"))


@pytest.mark.parametrize(
    ("suffix", "writable"),
    [
        ("swarm:proof:claim:t1", True),
        ("swarm:proof:agents", True),
        ("swarm:proof:hosts", True),
        ("swarm:proof:executions", True),
        ("swarm:proof:identity-conflicts", True),
        ("swarm:proof:desired-routes", True),
        ("swarm:proof:state-since", True),
        ("swarm:proof:ready", True),
        ("swarm:proof:restart-causes", True),
        ("swarm:proof:transfers", True),
        ("swarm:proof:handoff:t1", True),
        ("swarm:proof:handoff-seat:t1", True),
        ("swarm:proof:handoff-envelope:t1", True),
        ("swarm:proof:findings", True),
        ("swarm:proof:checks:https://github.com/o/r/pull/1", True),
        ("swarm:proof:checks:approval:https://github.com/o/r/pull/1", True),
        ("swarm:proof:checks:green:https://github.com/o/r/pull/1", True),
        ("swarm:proof:merge-stall", True),
        ("swarm:proof:merge-stall-notice", True),
        ("swarm:proof:hive-placement-waits", True),
        ("swarm:proof:dev-red", True),
        ("swarm:proof:prerequisite-waits", True),
        ("swarm:proof:stage-covers", True),
        ("swarm:proof:ledger-ready", False),
        ("swarm:proof:gate-lift-drops", True),
        ("swarm:proof:gate-lifts:tasks:t1", True),
        ("swarm:proof:gate-lifts:agents:engineer@0001-0001", False),
        ("swarm:proof:execution-publishing", True),
        ("swarm:proof:codex-transport", True),
        ("swarm:proof:codex-endpoints", True),
        ("swarm:proof:codex-openings", True),
        ("swarm:proof:codex-viewers", True),
        ("swarm:proof:launch-endings", True),
        ("swarm:proof:spawned", True),
        ("seat:eng-1@proof:recaps", True),
        ("seat:eng-1@proof:learned", True),
        ("seat-of:engineer@0001-0001:exit", True),
        ("swarm:proof:config", False),
        ("swarm:proof:claim-journal:t1", False),
        ("swarm:proof:task-authority:t1", False),
        ("swarm:proof:tick-lock", False),
        ("swarm:proof:launches", False),
        ("swarm:index", False),
        ("swarm:proof:dev-red-runs", False),
        ("seat:eng-1@proof:culture", False),
        ("names:engineer@0001-0001", False),
    ],
)
def test_a_member_writes_the_keys_a_worker_uses_for_done_ready_park_wait_and_status(
    suffix: str, writable: bool
) -> None:
    from fnmatch import fnmatchcase

    key = f"{ROOT}:{suffix}"
    patterns = [pattern[1:] for pattern in auth._acl_keys("m1") if pattern.startswith("~")]

    assert any(fnmatchcase(key, pattern) for pattern in patterns) is writable


def test_a_member_writes_the_keys_swarm_block_and_swarm_learned_write():
    from fnmatch import fnmatchcase

    from scripts.inbox.seats import SeatMemory
    from scripts.swarm import dev_red

    patterns = [pattern[1:] for pattern in auth._acl_keys("m1") if pattern.startswith("~")]

    memory = SeatMemory(None)
    for key in (
        dev_red.key("proof"),
        memory.key("eng-1@proof", "learned"),
        memory.learned_index("proof"),
        f"{memory.learned_index('proof')}:listed",
    ):
        assert any(fnmatchcase(key, pattern) for pattern in patterns), key


@pytest.mark.feature("review-record-post")
@pytest.mark.parametrize("granted", [True, False])
def test_a_member_reviewer_posts_findings_only_with_the_review_keys(granted: bool) -> None:
    import fakeredis
    from redis.exceptions import ResponseError

    from scripts.review import record
    from tests.review.fakes import HEAD, REVIEWER, URL, FakeForge

    fake_server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=fake_server, decode_responses=True)
    patterns = [pattern for pattern in auth._acl_keys("m1") if granted or ":review" not in pattern]
    admin.acl_setuser(
        "hive-m1", enabled=True, nopass=True, categories=auth.ACL_CATEGORIES, keys=patterns, channels=auth.ACL_PATTERNS
    )
    member = fakeredis.FakeRedis(server=fake_server, decode_responses=True, username="hive-m1")
    member.auth("", username="hive-m1")
    host = store.RedisStore(admin)
    if granted:
        posted = record.post(store.RedisStore(member), "proof", FakeForge(), URL, REVIEWER, "r1", ["First"])
        assert record.read(host, "proof", URL, HEAD) == posted
        assert admin.hgetall(host.key("proof", "review-tasks")) == {"r1": "1"}
    else:
        with pytest.raises(ResponseError):
            record.post(store.RedisStore(member), "proof", FakeForge(), URL, REVIEWER, "r1", ["First"])
        assert record.read(host, "proof", URL, HEAD) is None
        assert admin.hgetall(host.key("proof", "review-tasks")) == {}


def test_the_grant_sizes_and_member_record(admin, redis_lib):
    grant = auth.mint(admin, "laptop", PUBLIC)
    password = redis_lib.connection.parse_url(grant["redis_url"])["password"]

    assert len(grant["id"]) == 16
    int(grant["id"], 16)
    assert len(password) == 43
    assert len(grant["ledger_credential"]) == 43
    assert auth.member(admin, grant["id"]) == {
        "name": "laptop",
        "ledger": hashlib.sha256(grant["ledger_credential"].encode()).hexdigest(),
        "agents": {},
    }
    assert admin.acl_getuser(f"hive-{grant['id']}")["flags"] == ["on"]


def test_the_member_url_replaces_credentials_already_in_the_hive_url(admin):
    grant = auth.mint(admin, "laptop", "redis://admin:secret@hive.example:6380/2")

    assert "admin" not in grant["redis_url"]
    assert "secret" not in grant["redis_url"]
    assert grant["redis_url"].endswith("@hive.example:6380/2")


def test_a_refused_acl_user_leaves_no_member_records(admin, redis_lib, monkeypatch):
    def refuse(*args, **kwargs):
        raise redis_lib.exceptions.ResponseError("ERR Error in ACL SETUSER modifier")

    monkeypatch.setattr(admin, "acl_setuser", refuse)

    with pytest.raises(auth.HiveError) as refused:
        auth.mint(admin, "laptop", PUBLIC)

    assert str(refused.value) == "Redis refused the new member (ERR Error in ACL SETUSER modifier)"
    assert auth.members(admin) == {}
    assert admin.smembers(auth.INDEX) == set()
    assert admin.acl_users() == ["default"]


def _narrowed(admin, member_id):
    user = f"hive-{member_id}"
    minted = admin.acl_getuser(user)
    admin.acl_setuser(
        user, reset_keys=True, reset_channels=True, keys=["~stale"], channels=["stale"], categories=["-@all"]
    )
    assert f"~{ROOT}:seat:*:learned" not in admin.acl_getuser(user)["keys"]
    return user, minted


def test_regrant_gives_every_existing_member_the_current_rules_and_keeps_its_password(admin):
    narrowed = [_narrowed(admin, auth.mint(admin, name, PUBLIC)["id"]) for name in ("laptop", "desk")]

    auth.regrant(admin)

    for user, minted in narrowed:
        granted = admin.acl_getuser(user)
        assert f"~{ROOT}:seat:*:learned" in granted["keys"]
        for rule in ("keys", "channels", "categories", "passwords", "flags"):
            assert granted[rule] == minted[rule], rule


def test_serve_regrants_every_member_before_it_serves(admin, monkeypatch, capsys):
    user, minted = _narrowed(admin, auth.mint(admin, "laptop", PUBLIC)["id"])
    served = []

    class Endpoint:
        server_address = ("127.0.0.1", 8770)

        def serve_forever(self):
            served.append(admin.acl_getuser(user)["keys"])

    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(server, "make_server", lambda *args, **kwargs: Endpoint())

    assert cli.main(["serve", "--redis-url", PUBLIC]) == 0
    assert served == [minted["keys"]]


def test_revoke_cuts_both_credentials(admin):
    grant = auth.mint(admin, "laptop", PUBLIC)
    other = auth.mint(admin, "desk", PUBLIC)

    auth.revoke(admin, grant["id"])

    assert auth.ledger_member(admin, grant["ledger_credential"]) is None
    assert sorted(auth.members(admin)) == [other["id"]]
    assert sorted(admin.acl_users()) == ["default", f"hive-{other['id']}"]
    assert auth.ledger_member(admin, other["ledger_credential"]) == other["id"]
    assert admin.smembers(auth.INDEX) == {other["id"]}


def test_revoking_an_unknown_member_is_refused(admin):
    with pytest.raises(auth.HiveError, match="^no hive member nobody$"):
        auth.revoke(admin, "nobody")


def test_a_rediss_url_keeps_tls_and_its_query(admin):
    grant = auth.mint(admin, "laptop", "rediss://hive.example:6380/0?ssl_ca_certs=/ca.pem")

    assert grant["redis_url"].startswith(f"rediss://hive-{grant['id']}:")
    assert grant["redis_url"].endswith("@hive.example:6380/0?ssl_ca_certs=/ca.pem")


def test_the_env_file_is_private_and_holds_both_credentials(tmp_path):
    grant = {"id": "ab12", "name": "laptop", "ledger_credential": "led", "redis_url": "redis://hive-ab12:pw@h:1/0"}

    path = auth.write_env(tmp_path / "home", "http://hive.example:8770", grant)

    assert path == tmp_path / "home" / "hive.env"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text() == (
        "AGENTIHOOKS_HIVE_ID=ab12\n"
        "AGENTIHOOKS_HIVE_NAME=laptop\n"
        "AGENTIHOOKS_HIVE_URL=http://hive.example:8770\n"
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL=led\n"
        "AGENTIHOOKS_HIVE_REDIS_URL=redis://hive-ab12:pw@h:1/0\n"
    )


@pytest.mark.parametrize("bus_url", ["nats://bus.example.test:4222", "tls://other.example.test:4443"])
def test_joined_settings_select_the_delivered_nats_bus(tmp_path, bus_url):
    from dotenv import dotenv_values

    from scripts.events.config import BusConfig

    grant = {
        "id": "worker",
        "ledger_credential": "fixture",
        "redis_url": "redis://redis.example.test/0",
        "nats_credentials": "fixture bus credential",
        "bus_url": bus_url,
        "bus_scoped": True,
        "bus_swarms": ["rig"],
    }
    path = auth.write_env(tmp_path, "https://hive.example.test", grant)
    saved = dotenv_values(path)
    config = BusConfig.from_environ(saved)
    assert config.backend == "nats"
    assert config.url == bus_url
    assert saved["AGENTIHOOKS_BUS_BIND"] == "1"
    assert saved["AGENTIHOOKS_BUS_SCOPED"] == "1"
    assert saved["AGENTIHOOKS_BUS_SWARMS"] == "rig"
    assert saved["AGENTIHOOKS_BUS_CREDENTIALS"] == str(tmp_path / auth.NATS_CREDS_FILE)


def test_rejoining_tightens_an_existing_env_file(tmp_path):
    (tmp_path / "hive.env").write_text("old\n")
    (tmp_path / "hive.env").chmod(0o644)
    grant = {"id": "ab12", "name": "laptop", "ledger_credential": "led", "redis_url": "redis://u:p@h:1/0"}

    auth.write_env(tmp_path, "http://hive", grant)

    assert stat.S_IMODE((tmp_path / "hive.env").stat().st_mode) == 0o600
    assert "old" not in (tmp_path / "hive.env").read_text()


def test_a_new_env_file_is_created_private_in_a_new_home(tmp_path, monkeypatch):
    monkeypatch.setattr(auth.os, "fchmod", lambda fd, mode: None)
    previous = os.umask(0)
    try:
        path = auth.write_env(
            tmp_path / "a" / "b", "http://hive", {"id": "i", "ledger_credential": "l", "redis_url": "r"}
        )
    finally:
        os.umask(previous)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.fixture
def hive(admin):
    httpd = server.make_server(admin, PUBLIC, "127.0.0.1", 0)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


@pytest.mark.parametrize(
    ("path", "body", "status", "error"),
    [
        ("/other", b'{"ledger_credential": "x"}', 404, "not found"),
        ("/hive/join", b'{"code": "x"}', 404, "not found"),
        (server.REFRESH_PATH, b"not json", 400, server.BAD_REFRESH_BODY),
        (server.REFRESH_PATH, b"{}", 400, server.BAD_REFRESH_BODY),
        (server.REFRESH_PATH, b'{"ledger_credential": 1}', 400, server.BAD_REFRESH_BODY),
        (server.REFRESH_PATH, b'{"ledger_credential": null}', 400, server.BAD_REFRESH_BODY),
        (server.REFRESH_PATH, b"[]", 400, server.BAD_REFRESH_BODY),
        (
            server.REFRESH_PATH,
            b'{"ledger_credential": "' + b"x" * server.MAX_BODY + b'"}',
            400,
            server.BAD_REFRESH_BODY,
        ),
    ],
)
def test_the_hive_endpoint_refuses_join_and_other_paths_and_bad_bodies(hive, path, body, status, error):
    request = urllib.request.Request(hive + path, data=body, method="POST")

    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)

    assert refused.value.code == status
    assert json.load(refused.value) == {"error": error}


def test_cli_revoke(admin, monkeypatch, capsys):
    monkeypatch.setattr(cli, "redis_client", lambda: admin)

    grant = auth.mint(admin, "laptop", PUBLIC)
    assert cli.main(["revoke", grant["id"]]) == 0
    assert capsys.readouterr().out == f"revoked {grant['id']}\n"
    assert cli.main(["revoke", grant["id"]]) == 1
    assert capsys.readouterr().err == f"hive revoke refused: no hive member {grant['id']}\n"


def _token_bao() -> "TokenBao":
    """A token fake holding two live member tokens, one per accessor the members below keep."""
    from tests.hive.test_invite import TokenBao

    fake = TokenBao()
    fake.tokens = {"accessor-laptop": "token-laptop", "accessor-desk": "token-desk"}
    return fake


def _client(fake: "TokenBao") -> openbao_kv.OpenBao:
    return openbao_kv.OpenBao(BAO_URL, BAO_TOKEN, fake)


@pytest.mark.feature("hive-member-openbao-token")
def test_revoke_ends_the_member_openbao_token_while_other_members_keep_theirs(admin: "Redis") -> None:
    fake = _token_bao()
    grant = auth.mint(admin, "laptop", PUBLIC, "accessor-laptop")
    other = auth.mint(admin, "desk", PUBLIC, "accessor-desk")

    auth.revoke(admin, grant["id"], _client(fake))

    assert fake.revoked == ["accessor-laptop"]
    assert fake.tokens == {"accessor-desk": "token-desk"}
    assert sorted(auth.members(admin)) == [other["id"]]
    assert (auth.member(admin, other["id"]) or {}).get("openbao_accessor") == "accessor-desk"
    assert sorted(admin.acl_users()) == ["default", f"hive-{other['id']}"]


@pytest.mark.feature("hive-member-openbao-token")
def test_a_member_holding_a_token_is_not_revoked_without_an_openbao_client(admin: "Redis") -> None:
    grant = auth.mint(admin, "laptop", PUBLIC, "accessor-laptop")

    with pytest.raises(
        auth.HiveError, match=f"^{grant['id']} holds an OpenBao token; set OPENBAO_URL and OPENBAO_TOKEN"
    ):
        auth.revoke(admin, grant["id"])

    assert sorted(auth.members(admin)) == [grant["id"]]
    assert auth.ledger_member(admin, grant["ledger_credential"]) == grant["id"]
    assert f"hive-{grant['id']}" in admin.acl_users()


@pytest.mark.feature("hive-member-openbao-token")
def test_a_refused_token_revoke_keeps_the_member_whole(admin: "Redis") -> None:
    from tests.hive.test_invite import TokenBao

    grant = auth.mint(admin, "laptop", PUBLIC, "accessor-gone")

    with pytest.raises(auth.HiveError, match=f"the OpenBao token of {grant['id']} was not revoked .*invalid accessor"):
        auth.revoke(admin, grant["id"], _client(TokenBao()))

    assert (auth.member(admin, grant["id"]) or {}).get("openbao_accessor") == "accessor-gone"
    assert f"hive-{grant['id']}" in admin.acl_users()


@pytest.mark.feature("hive-member-openbao-token")
def test_a_revoke_retried_after_its_token_ended_does_not_revoke_the_token_again(
    admin: "Redis", monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import redis_acl

    fake = _token_bao()
    grant = auth.mint(admin, "laptop", PUBLIC, "accessor-laptop")
    saves = redis_acl.save

    def refused_once(client: "Redis") -> None:
        monkeypatch.setattr(redis_acl, "save", saves)
        raise redis_acl.Refused("ACL SAVE refused")

    monkeypatch.setattr(redis_acl, "save", refused_once)
    with pytest.raises(auth.HiveError, match="run revoke again"):
        auth.revoke(admin, grant["id"], _client(fake))
    auth.revoke(admin, grant["id"], _client(fake))

    assert fake.revoked == ["accessor-laptop"]
    assert auth.members(admin) == {}


@pytest.mark.feature("hive-member-openbao-token")
def test_cli_revoke_ends_the_member_openbao_token(
    admin: "Redis", monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _token_bao()
    grant = auth.mint(admin, "laptop", PUBLIC, "accessor-laptop")
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setenv(openbao_kv.URL_ENV, BAO_URL)
    monkeypatch.setenv(openbao_kv.TOKEN_ENV, BAO_TOKEN)
    monkeypatch.setattr(urllib.request, "urlopen", fake)

    assert cli.main(["revoke", grant["id"]]) == 0

    assert capsys.readouterr().out == f"revoked {grant['id']}\n"
    assert fake.revoked == ["accessor-laptop"]
    assert fake.tokens == {"accessor-desk": "token-desk"}


def test_a_hive_endpoint_off_loopback_needs_tls(admin):
    with pytest.raises(
        auth.HiveError,
        match="^a hive endpoint off loopback hands out credentials, so it needs --tls-cert and --tls-key$",
    ):
        server.make_server(admin, PUBLIC, "0.0.0.0", 0)


@pytest.mark.parametrize(
    ("host", "loopback"), [("127.0.0.1", True), ("localhost", True), ("0.0.0.0", False), ("", False)]
)
def test_is_loopback(host, loopback):
    assert server.is_loopback(host) is loopback


@pytest.fixture
def cert(tmp_path):
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
            "-keyout",
            tmp_path / "key.pem",
            "-out",
            tmp_path / "cert.pem",
        ],
        check=True,
        capture_output=True,
    )
    return str(tmp_path / "cert.pem"), str(tmp_path / "key.pem")


def test_a_stalled_tls_client_does_not_block_an_https_refresh(admin, cert, tmp_path, monkeypatch, capsys):
    httpd = server.make_server(admin, PUBLIC, "localhost", 0, cert)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    stalled = socket.create_connection(("localhost", httpd.server_address[1]))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    trusting = ssl.create_default_context(cafile=cert[0])
    real = urllib.request.urlopen
    monkeypatch.setattr(
        urllib.request, "urlopen", lambda request, timeout: real(request, timeout=timeout, context=trusting)
    )
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", f"https://localhost:{httpd.server_address[1]}")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", auth.mint(admin, "laptop", PUBLIC)["ledger_credential"])
    try:
        assert cli.main(["refresh"]) == 0
    finally:
        stalled.close()
        httpd.shutdown()
        httpd.server_close()

    assert capsys.readouterr().out.startswith("refreshed the Redis credential of hive member ")
    assert (tmp_path / "home" / "hive.env").exists()


def test_an_unreadable_tls_certificate_is_refused(admin):
    with pytest.raises(auth.HiveError, match=r"^the TLS certificate or key cannot be loaded \("):
        server.make_server(admin, PUBLIC, "127.0.0.1", 0, ("/missing.pem", "/missing.pem"))


def test_refresh_reports_a_body_that_is_not_json(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", "led")
    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: io.BytesIO(b"<html>"))

    assert cli.main(["refresh"]) == 1

    assert (
        capsys.readouterr().err
        == "hive refresh refused: the hive at http://127.0.0.1:1 answered with a body that is not JSON\n"
    )


@pytest.mark.parametrize(
    ("environ", "url"),
    [
        ({}, store.DEFAULT_URL),
        ({"AGENTIHOOKS_HIVE_REDIS_URL": "redis://hive-a:p@h:1/0"}, store.DEFAULT_URL),
        (
            {"AGENTIHOOKS_DEPLOYMENT": "local", "AGENTIHOOKS_HIVE_REDIS_URL": "redis://hive-a:p@h:1/0"},
            store.DEFAULT_URL,
        ),
        ({"AGENTIHOOKS_DEPLOYMENT": "compose", "AGENTIHOOKS_SWARM_REDIS_URL": "redis://r:6379/0"}, "redis://r:6379/0"),
        (
            {
                "AGENTIHOOKS_DEPLOYMENT": "compose",
                "AGENTIHOOKS_SWARM_REDIS_URL": "redis://r:6379/0",
                "AGENTIHOOKS_HIVE_REDIS_URL": "redis://hive-a:p@h:1/0",
            },
            "redis://hive-a:p@h:1/0",
        ),
        (
            {"AGENTIHOOKS_DEPLOYMENT": "distributed", "AGENTIHOOKS_HIVE_REDIS_URL": "rediss://hive-a:p@h:1/0"},
            "rediss://hive-a:p@h:1/0",
        ),
    ],
)
def test_redis_url_uses_the_hive_credential_only_outside_local_mode(environ, url):
    assert store.redis_url(environ) == url


def test_redis_client_connects_over_tls_for_a_rediss_url(redis_lib, monkeypatch):
    monkeypatch.setattr(redis_lib.Redis, "ping", lambda self: True)

    client = store.redis_client(
        {"AGENTIHOOKS_DEPLOYMENT": "distributed", "AGENTIHOOKS_HIVE_REDIS_URL": "rediss://hive-a:p@h:1/0"}
    )

    assert client.connection_pool.connection_class is redis_lib.connection.SSLConnection
    assert client.connection_pool.connection_kwargs["username"] == "hive-a"


def test_a_member_credential_runs_a_checked_wait_and_a_cover_and_no_other_writes(monkeypatch):
    import fakeredis
    from redis.exceptions import NoPermissionError

    from scripts.swarm import idle, prerequisite_wait, stage_cover

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    admin.acl_setuser(
        "hive-m1",
        enabled=True,
        nopass=True,
        categories=auth.ACL_CATEGORIES,
        keys=auth._acl_keys("m1"),
        channels=auth.ACL_PATTERNS,
    )
    reads = {"GET", "HGET", "HGETALL", "HEXISTS", "EXISTS", "SMEMBERS", "SISMEMBER", "MGET", "HKEYS", "TTL", "PTTL"}

    # fakeredis drops %R~ read selectors, so reads the member's %R~ grant allows go through the admin client.
    class Member(fakeredis.FakeRedis):
        def execute_command(self, *args, **options):
            if str(args[0]).upper() in reads:
                return admin.execute_command(*args, **options)
            return super().execute_command(*args, **options)

    member = Member(server=server, decode_responses=True, username="hive-m1")
    member.auth("", username="hive-m1")
    assert member.acl_whoami() == "hive-m1"
    assert f"%R~{ROOT}:*" in auth._acl_keys("m1")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "redis://hive.example:6380/2")
    swarm = store.RedisStore(member)
    agent = store.AgentRecord(name="engineer@0001-0001", lane="eng", task="t1")
    held = {"kind": "checks", "target": "https://github.com/o/r/pull/1"}
    admin.hset(prerequisite_wait.key("proof"), "t1", "{}")

    prerequisite_wait.admit(swarm, "proof", agent, held, None, 1_000, False)
    idle.declare_wait(member, "proof", agent.name, 61_000, "checks", 1_000, on=held)
    covered = stage_cover.cover(
        swarm, "proof", {"phases": [{"id": "p1"}]}, stage_cover.Request("build", "phases/p1", "fix", "d"), 1_000
    )

    assert not admin.hexists(prerequisite_wait.key("proof"), "t1")
    assert idle.wait(member, "proof", agent.name)["on"] == held
    assert admin.exists(f"{ROOT}:hive:m1:swarm:proof:wait:{agent.name}")
    assert json.loads(admin.hget(swarm.key("proof", stage_cover.KEY), "build")) == covered
    for forbidden in (f"{ROOT}:hive:m2:swarm:proof:wait:{agent.name}", swarm.key("proof", "config")):
        with pytest.raises(NoPermissionError):
            member.set(forbidden, "write")


def test_a_member_credential_records_its_pull_request_and_voids_older_task_lifts(monkeypatch):
    import fakeredis
    from redis.exceptions import NoPermissionError

    from scripts.swarm import cli as swarm_cli

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    admin.acl_setuser(
        "hive-m1",
        enabled=True,
        nopass=True,
        categories=auth.ACL_CATEGORIES,
        keys=auth._acl_keys("m1"),
        channels=auth.ACL_PATTERNS,
    )
    reads = {"GET", "HGET", "HGETALL", "HEXISTS", "EXISTS", "SMEMBERS", "SISMEMBER", "MGET", "HKEYS", "HVALS", "HMGET"}

    # fakeredis drops %R~ read selectors, so reads the member's %R~ grant allows go through the admin client.
    class Member(fakeredis.FakeRedis):
        def execute_command(self, *args, **options):
            if str(args[0]).upper() in reads:
                return admin.execute_command(*args, **options)
            return super().execute_command(*args, **options)

    member = Member(server=server, decode_responses=True, username="hive-m1")
    member.auth("", username="hive-m1")
    host = store.RedisStore(admin)
    host.create(store.SwarmConfig("proof", "/repo", 1, 0, "running"))
    host.put_agent("proof", store.AgentRecord(name="engineer@0001-0001", lane="eng", task="t1"))
    host.put_gate_lift("proof", "tasks", "t1", "subagents", {"at": 1.0})
    url = "https://github.com/o/r/pull/3"
    updates = []

    class Ledger:
        def task(self, slug, task):
            return {"id": "t1", "lane": "eng", "state": "claimed"}

        def metadata(self, slug):
            return {"overview": ""}

        def update_task(self, slug, task, fields, by=None):
            updates.append((task, fields, by))

    swarm = store.RedisStore(member)
    # The agent listing reads through a read only Lua pipeline that fakeredis checks without the %R~ grant.
    swarm.agents = host.agents
    member.time = lambda: (100, 5)
    monkeypatch.setattr(swarm_cli, "connect", lambda: swarm)
    monkeypatch.setattr(swarm_cli, "LedgerClient", Ledger)
    monkeypatch.setattr(swarm_cli, "pull_branch", lambda pull: ("", ""))
    monkeypatch.setattr("scripts.gates.intent.stamp_body", lambda *args, **kwargs: False)

    assert swarm_cli.main(["proof", "--as", "engineer@0001-0001", "pr", url]) == 0

    assert updates == [("t1", {"state": "pr", "awaiting": "", "pr_url": url}, "engineer@0001-0001")]
    assert host.gate_lift("proof", "tasks", "t1", "subagents") == {}
    assert admin.hget(host.key("proof", "gate-lift-drops"), "t1") == "100.000005"
    for record in ({"at": 100.000005}, {"url": url}):
        host.put_gate_lift("proof", "tasks", "t1", "subagents", record)
        assert host.gate_lift("proof", "tasks", "t1", "subagents") == {}
    host.put_gate_lift("proof", "tasks", "t1", "subagents", {"at": 100.00001})
    assert host.gate_lift("proof", "tasks", "t1", "subagents") == {"at": 100.00001}
    admin.hset(host.key("proof", "gate-lift-drops"), "t2", "0.5")
    host.put_gate_lift("proof", "tasks", "t2", "subagents", {"url": url})
    assert host.gate_lift("proof", "tasks", "t2", "subagents") == {}
    host.put_gate_lift("proof", "agents", "t1", "subagents", {"at": 1.0})
    assert host.gate_lift("proof", "agents", "t1", "subagents") == {"at": 1.0}
    with pytest.raises(NoPermissionError):
        member.hset(host.key("proof", "gate-lifts", "agents", "t1"), "subagents", "{}")


def test_a_member_credential_records_its_pull_request_before_a_lift_cleanup_refusal(monkeypatch):
    import fakeredis
    from redis.exceptions import NoPermissionError

    from scripts.swarm import cli as swarm_cli

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    starved = [pattern for pattern in auth._acl_keys("m1") if "gate-lift-drops" not in pattern]
    admin.acl_setuser(
        "hive-m1", enabled=True, nopass=True, categories=auth.ACL_CATEGORIES, keys=starved, channels=auth.ACL_PATTERNS
    )
    reads = {"GET", "HGET", "HGETALL", "HEXISTS", "EXISTS", "SMEMBERS", "SISMEMBER", "MGET", "HKEYS", "HVALS", "HMGET"}

    # fakeredis drops %R~ read selectors, so reads the member's %R~ grant allows go through the admin client.
    class Member(fakeredis.FakeRedis):
        def execute_command(self, *args, **options):
            if str(args[0]).upper() in reads:
                return admin.execute_command(*args, **options)
            return super().execute_command(*args, **options)

    member = Member(server=server, decode_responses=True, username="hive-m1")
    member.auth("", username="hive-m1")
    member.time = lambda: (100, 5)
    host = store.RedisStore(admin)
    host.create(store.SwarmConfig("proof", "/repo", 1, 0, "running"))
    host.put_agent("proof", store.AgentRecord(name="engineer@0001-0001", lane="eng", task="t1"))
    host.put_gate_lift("proof", "tasks", "t1", "subagents", {"at": 1.0})
    url = "https://github.com/o/r/pull/3"
    updates = []

    class Ledger:
        def task(self, slug, task):
            return {"id": "t1", "lane": "eng", "state": "claimed"}

        def metadata(self, slug):
            return {"overview": ""}

        def update_task(self, slug, task, fields, by=None):
            updates.append((task, fields, by))

    swarm = store.RedisStore(member)
    swarm.agents = host.agents
    monkeypatch.setattr(swarm_cli, "connect", lambda: swarm)
    monkeypatch.setattr(swarm_cli, "LedgerClient", Ledger)
    monkeypatch.setattr(swarm_cli, "pull_branch", lambda pull: ("", ""))
    monkeypatch.setattr("scripts.gates.intent.stamp_body", lambda *args, **kwargs: False)

    with pytest.raises(NoPermissionError):
        swarm_cli.main(["proof", "--as", "engineer@0001-0001", "pr", url])

    assert updates == [("t1", {"state": "pr", "awaiting": "", "pr_url": url}, "engineer@0001-0001")]


def _fenced_record_keys(client: object) -> list[str]:
    """Every key the fenced agent record and execution registry batch touches, read from the batch call itself."""
    from scripts.events.redis_state import RedisStateStore
    from scripts.swarm import fencing
    from scripts.tick.adapters.records_redis import RedisRecords
    from scripts.tick.ports.records import FencedBatch, LeaseFence, RecordWrite

    states = RedisStateStore(client, fencing.BUCKET)
    port = RedisRecords(client, touched=states.watch_key)
    sections = (*fencing.LOADED, fencing.ARCHIVE, fencing.ARCHIVED_NAMES)
    writes = tuple(RecordWrite("put", section, "k", -1, {}) for section in sections)
    keys, _ = port.batch_call("proof", FencedBatch(writes, LeaseFence("owner", 1, 0)))
    return [*keys, states.watch_key, states.revision_key]


def test_the_member_acl_writes_every_key_the_fenced_record_batch_touches() -> None:
    from fnmatch import fnmatchcase

    import fakeredis

    patterns = [pattern[1:] for pattern in auth._acl_keys("m1") if pattern.startswith("~")]
    keys = _fenced_record_keys(fakeredis.FakeRedis(decode_responses=True))

    assert [key for key in keys if not any(fnmatchcase(key, pattern) for pattern in patterns)] == []


@pytest.mark.feature("hive-member-queue-priority")
@pytest.mark.parametrize("denied", ["", "queue-priority-active", "queue-priority-displaced", "merge-priority-order"])
def test_a_member_queue_applies_priority_or_reports_a_permission_refusal(
    monkeypatch: pytest.MonkeyPatch, denied: str
) -> None:
    from types import SimpleNamespace
    from typing import Any

    import fakeredis

    from scripts.swarm import ledger_events, merge_queue, queue_priority, queue_record
    from tests.swarm.test_merge_queue_priority import READ_PULL, URL, FakeQueue

    fake_server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=fake_server, decode_responses=True)
    patterns = [pattern for pattern in auth._acl_keys("m1") if not denied or not pattern.endswith(f":{denied}")]
    admin.acl_setuser(
        "hive-m1", enabled=True, nopass=True, categories=auth.ACL_CATEGORIES, keys=patterns, channels=auth.ACL_PATTERNS
    )
    reads = {"GET", "HGET", "HGETALL", "HEXISTS", "EXISTS", "SMEMBERS", "SISMEMBER", "MGET", "HKEYS", "HVALS", "HMGET"}
    writes: list[tuple[str, str]] = []

    class Member(fakeredis.FakeRedis):
        def execute_command(self, *args: Any, **options: Any) -> Any:
            command = str(args[0]).upper()
            if command in reads:
                return admin.execute_command(*args, **options)
            if command in {"SET", "DEL", "INCRBY", "INCR", "HSET", "HDEL"}:
                writes.append((command, str(args[1])))
            return super().execute_command(*args, **options)

    member = Member(server=fake_server, decode_responses=True, username="hive-m1")
    member.auth("", username="hive-m1")
    host = store.RedisStore(admin)
    host.create(store.SwarmConfig("proof", "/repo", 1, 0, "running"))
    swarm = store.RedisStore(member)
    queue = FakeQueue()
    ledger = SimpleNamespace(tasks_targeting=lambda slug, url: [{"id": "t9", "rank": "urgent", "pr_url": URL}])
    original = merge_queue.prioritize

    def prioritize(url: str, **kwargs: Any) -> dict[str, Any]:
        return original(url, run=queue.run, **kwargs)

    monkeypatch.setattr(ledger_events, "view", READ_PULL)
    monkeypatch.setattr(merge_queue, "prioritize", prioritize)
    monkeypatch.setattr(queue_record.Journal, "groups", lambda self: [])
    monkeypatch.setattr(queue_record.Journal, "write", lambda *args, **kwargs: None)
    monkeypatch.setattr(queue_priority.lab_control, "acknowledge", lambda *args: {"accepted": True})

    result = merge_queue.operate(
        "queue", URL, run=queue.run, priority=lambda: queue_priority.automatic(swarm, "proof", URL, ledger)
    )

    assert result["queued"] is True
    if denied:
        assert "permission" in "; ".join(result["priority"]["errors"]).lower()
        assert [entry["pullRequest"]["id"] for entry in queue.entries] == ["P1", "P2", "P3", "P9"]
        assert queue.mutations == [("queue", 9)]
    else:
        assert result["priority"]["errors"] == []
        assert [entry["pullRequest"]["id"] for entry in queue.entries] == ["P1", "P9", "P2", "P3"]
        assert queue.mutations == [("queue", 9), ("dequeue", 3), ("dequeue", 2), ("queue", 2), ("queue", 3)]
        assert {key for _, key in writes} == {
            swarm.key("proof", queue_priority.ACTIVE),
            swarm.key("proof", queue_priority.DISPLACED),
            swarm.key("proof", queue_priority.ORDER),
        }
        assert admin.get(swarm.key("proof", queue_priority.ORDER)) == "2"
        assert not admin.exists(swarm.key("proof", queue_priority.DISPLACED))
    assert not admin.exists(swarm.key("proof", queue_priority.ACTIVE))


@pytest.mark.feature("hive-member-expert-complete")
def test_a_member_writes_the_expert_keys_a_completion_writes_and_no_other_expert_key() -> None:
    from fnmatch import fnmatchcase

    patterns = [pattern[1:] for pattern in auth._acl_keys("m1") if pattern.startswith("~")]

    def writable(slug: str, part: str) -> bool:
        return any(fnmatchcase(f"{store.PREFIX}:{slug}:{part}", pattern) for pattern in patterns)

    for slug in ("proof", "other"):
        assert [part for part in COMPLETION_KEYS if not writable(slug, part)] == []
        assert [part for part in STARTER_KEYS if writable(slug, part)] == []


@pytest.mark.feature("hive-member-expert-complete")
@pytest.mark.parametrize("denied", [(), *((key,) for key in COMPLETION_KEYS), COMPLETION_KEYS])
def test_a_member_expert_ends_its_lineage_on_a_proof_and_is_refused_without_one_of_its_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, denied: tuple[str, ...]
) -> None:
    from typing import Any

    import fakeredis
    from redis.exceptions import NoPermissionError

    from scripts.swarm import cli as swarm_cli
    from scripts.swarm import ledger_events
    from tests.handoff.test_mission_proof import VALID
    from tests.swarm.test_expert_mission import GOOD

    expert = "expert@a1b2c3-0001"
    fake_server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=fake_server, decode_responses=True)
    taken = tuple(f":{key}" for key in denied)
    patterns = [pattern for pattern in auth._acl_keys("m1") if not pattern.endswith(taken)]
    admin.acl_setuser(
        "hive-m1", enabled=True, nopass=True, categories=auth.ACL_CATEGORIES, keys=patterns, channels=auth.ACL_PATTERNS
    )
    reads = {"GET", "HGET", "HGETALL", "HEXISTS", "EXISTS", "SMEMBERS", "SISMEMBER", "MGET", "HKEYS", "HVALS", "HMGET"}

    class Member(fakeredis.FakeRedis):
        """The member's client: fakeredis drops the read only grant, so the reads it allows go through the admin."""

        def execute_command(self, *args: Any, **options: Any) -> Any:
            if str(args[0]).upper() in reads:
                return admin.execute_command(*args, **options)
            return super().execute_command(*args, **options)

    member = Member(server=fake_server, decode_responses=True, username="hive-m1")
    member.auth("", username="hive-m1")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "redis://hive.example:6380/2")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", expert)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr("hooks.context.broadcast.session_name", lambda pid: "")
    host = store.RedisStore(admin)
    host.create(store.SwarmConfig("sw", "/repo", 1, 0, "running"))
    lineage = expert_lineage.start(host, "sw", GOOD, "/missions/batch.md", "xhigh", "master@a1b2c3-0001", 1_000)
    host.put_agent("sw", store.AgentRecord(expert, "expert", lineage.id, seat=lineage.seat, state="working"))
    swarm = store.RedisStore(member)
    swarm.agents = host.agents
    monkeypatch.setattr(swarm_cli, "connect", lambda: swarm)
    monkeypatch.setattr(ledger_events, "view", lambda url: ledger_events.PullRequest("MERGED", 5, 1, False, True))
    proof = tmp_path / "proof.md"
    proof.write_text(VALID, encoding="utf-8")
    complete = ["sw", "expert", "complete", str(proof)]

    for refused in STARTER_KEYS:
        with pytest.raises(NoPermissionError):
            member.set(swarm.key("sw", refused), "write")
    if denied:
        with pytest.raises(NoPermissionError):
            swarm_cli.main(complete)
        assert expert_lineage.get(host, "sw", lineage.id) == lineage
        assert not expert_lineage.proof(host, "sw", lineage.id)
        assert expert_lineage.running(host, "sw") == [lineage] and expert_lineage.closing(host, "sw") == []
        assert [agent.state for agent in host.agents("sw") if agent.name == expert] == ["working"]
    else:
        assert swarm_cli.main(complete) == 0
        ended = expert_lineage.get(host, "sw", lineage.id)
        assert (ended.state, ended.ended_by) == (expert_lineage.COMPLETE, expert)
        assert expert_lineage.proof(host, "sw", lineage.id) == VALID
        assert expert_lineage.running(host, "sw") == [] and expert_lineage.closing(host, "sw") == []
        assert [agent.state for agent in host.agents("sw") if agent.name == expert] == ["finished"]
