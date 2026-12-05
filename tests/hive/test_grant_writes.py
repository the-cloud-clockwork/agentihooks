import hashlib
import json
import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

from scripts.hive import auth, cli, grant_writes, hive_state, server
from scripts.swarm.keyspace import ROOT

pytestmark = pytest.mark.unit

PUBLIC = "redis://hive.example:6380/2"
STREAM = f"{ROOT}-hive:grant-writes"
EVENT = "hive-grant-replaced"
REVISION = "0123456789abcdef0123456789abcdef01234567"
REPO = Path(__file__).resolve().parents[2]
RULES = {"keys", "channels", "categories", "commands"}
FORBIDDEN_FIELDS = {"passwords", "password", "password_digest", "ledger_credential", "redis_url", "selectors", "flags"}


@pytest.fixture
def admin() -> Any:
    import fakeredis

    return fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)


@pytest.fixture(autouse=True)
def revision(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_REVISION", REVISION)


def _streamed(admin: Any) -> list[dict[str, Any]]:
    return [json.loads(fields["record"]) for _, fields in admin.xrange(STREAM)]


@pytest.fixture(autouse=True)
def grant_log(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger=grant_writes.LOG.name)


def _logged(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [json.loads(record.getMessage()) for record in caplog.records if record.name == grant_writes.LOG.name]


def _fields(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {field for inner in value.values() for field in _fields(inner)}
    if isinstance(value, list):
        return {field for inner in value for field in _fields(inner)}
    return set()


def _secrets(*grants: dict[str, Any]) -> list[str]:
    passwords = [urlsplit(grant["redis_url"]).password or "" for grant in grants]
    digests = [hashlib.sha256(password.encode()).hexdigest() for password in passwords]
    ledgers = [grant["ledger_credential"] for grant in grants if "ledger_credential" in grant]
    return [*passwords, *digests, *ledgers]


def _secret_free(record: dict[str, Any], secrets: list[str]) -> None:
    text = json.dumps(record)
    assert not FORBIDDEN_FIELDS & _fields(record)
    assert all(secret and secret not in text for secret in secrets)


def _rules(admin: Any, user: str) -> dict[str, Any]:
    granted = admin.acl_getuser(user)
    return {rule: granted[rule] for rule in RULES}


def _narrow(admin: Any, member_id: str) -> None:
    admin.acl_setuser(
        f"hive-{member_id}",
        reset_keys=True,
        reset_channels=True,
        keys=["~stale"],
        channels=["stale"],
        categories=["-@all"],
    )


@pytest.mark.feature("hive-grant-replace-record")
def test_mint_and_refresh_each_record_their_grant_replacement_without_secrets(
    admin: Any, caplog: pytest.LogCaptureFixture
) -> None:
    grant = auth.mint(admin, "laptop", PUBLIC)
    minted_rules = _rules(admin, f"hive-{grant['id']}")
    refreshed = auth.refresh(admin, grant["ledger_credential"], PUBLIC)

    streamed = _streamed(admin)
    assert _logged(caplog) == streamed
    assert [record["writer"] for record in streamed] == ["mint", "refresh"]
    minted, renewed = streamed
    user = f"hive-{grant['id']}"
    for record in (minted, renewed):
        assert record["event"] == EVENT
        assert record["revision"] == REVISION
        assert record["member_count"] == 1
        assert [member["user"] for member in record["members"]] == [user]
        assert record["members"][0]["after"] == minted_rules
        assert f"~{ROOT}:hive:{grant['id']}" in record["members"][0]["after"]["keys"]
        _secret_free(record, _secrets(grant, refreshed))
    assert renewed["members"][0]["before"] == minted_rules

    record = auth.grant(admin, grant["id"], "rotated", "refresh")

    assert record == _streamed(admin)[-1] == _logged(caplog)[-1]
    _secret_free(record, ["rotated", hashlib.sha256(b"rotated").hexdigest()])


@pytest.mark.feature("hive-grant-replace-record")
def test_startup_regrant_records_every_indexed_member_with_its_rules_before_and_after(
    admin: Any, caplog: pytest.LogCaptureFixture
) -> None:
    grants = [auth.mint(admin, name, PUBLIC) for name in ("laptop", "desk")]
    full = {f"hive-{grant['id']}": _rules(admin, f"hive-{grant['id']}") for grant in grants}
    for grant in grants:
        _narrow(admin, grant["id"])
    narrowed = {user: _rules(admin, user) for user in full}
    caplog.clear()

    record = auth.regrant(admin)

    regranted = _streamed(admin)[-1]
    assert record == regranted
    assert _logged(caplog) == [regranted]
    assert regranted["event"] == EVENT
    assert regranted["writer"] == "regrant"
    assert regranted["revision"] == REVISION
    assert regranted["member_count"] == len(hive_state.index(admin)) == 2
    assert {member["user"]: member["before"] for member in regranted["members"]} == narrowed
    assert {member["user"]: member["after"] for member in regranted["members"]} == full
    _secret_free(regranted, _secrets(*grants))


@pytest.mark.feature("hive-grant-replace-record")
def test_serve_logs_the_startup_regrant_record_with_the_indexed_member_count(
    admin: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    for name in ("laptop", "desk"):
        auth.mint(admin, name, PUBLIC)
    grant_writes.LOG.setLevel(logging.NOTSET)
    caplog.clear()
    configured: list[dict[str, Any]] = []

    class Endpoint:
        server_address = ("127.0.0.1", 8770)

        def serve_forever(self) -> None:
            return None

    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: configured.append(kwargs))
    monkeypatch.setattr(cli, "redis_client", lambda: admin)
    monkeypatch.setattr(cli.ledger_ca, "served", lambda: None)
    monkeypatch.setattr(server, "make_server", lambda *args, **kwargs: Endpoint())

    assert cli.main(["serve", "--redis-url", PUBLIC]) == 0

    assert configured == [{"format": "%(message)s"}]
    assert grant_writes.LOG.level == logging.INFO
    logged = _logged(caplog)
    assert [record["writer"] for record in logged] == ["regrant"]
    assert logged[0]["member_count"] == len(hive_state.index(admin)) == 2


@pytest.mark.feature("hive-grant-replace-record")
def test_the_swarm_image_bakes_the_commit_it_was_built_from_as_the_writer_revision() -> None:
    final_stage = (REPO / "Dockerfile").read_text().rsplit("\nFROM ", 1)[1]
    assert "\nARG REVISION=unknown\nENV AGENTIHOOKS_REVISION=$REVISION\n" in final_stage
    workflow = yaml.safe_load((REPO / ".github/workflows/swarm-image.yml").read_text())
    build = next(step for step in workflow["jobs"]["publish"]["steps"] if step.get("name") == "Build and push")
    assert "REVISION=${{ github.sha }}" in build["with"].get("build-args", "").splitlines()
