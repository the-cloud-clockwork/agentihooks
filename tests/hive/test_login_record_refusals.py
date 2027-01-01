"""A command on a hive never asks the server for the login records, which the login of a hive may not read."""

from collections.abc import Iterator
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events import nats, record_names
from scripts.events.config import BusConfig
from scripts.feature_checks import login_records_asked
from scripts.hive import auth, nats_grant, scope
from scripts.hive import cli as hive_cli
from scripts.inbox import records
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering
from scripts.storage.errors import NotPermitted
from scripts.swarm import cli, fresh_proof
from scripts.swarm.store import RedisStore
from scripts.swarm_v2.accounts import stored_accounts
from tests.hive.test_nats_grant import _signed, _user_creds
from tests.hive.test_nats_grant import signer as signer
from tests.swarm.test_status_member_reads import swarm

LOGIN_STREAM = f"KV_{record_names.LOGIN_BUCKET}"
LOGIN_KEY = f"{auth.PREFIX}:member:m1"


@dataclass
class Hive:
    """A swarm on a real server, seen with the login of one hive. asked holds every subject that login sent."""

    client: StoreClient
    bus: Any
    asked: list[str]

    def refusals(self) -> tuple[list[str], str]:
        return [subject for subject in self.asked if LOGIN_STREAM in subject], self.bus._refusals.newest()


@pytest.fixture
def state_admin(request: pytest.FixtureRequest) -> bool:
    return getattr(request, "param", False)


@pytest.fixture
def hive(signer: nats_grant.Signer, state_admin: bool, monkeypatch: pytest.MonkeyPatch) -> Iterator[Hive]:
    claims = nats_grant.member_claims("reader", ("sw",), member="m1", state_admin=state_admin)
    login = _signed(signer, "hive", {**nats_grant.user_claims(), **claims, "sub": {}})
    hub = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "hub")))
    used = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=login, provision=False))
    try:
        everything = Answering(hub, record_names.BUCKET, record_names.LOGIN_BUCKET)
        everything.provision()
        everything.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        admin = StoreClient(lambda: everything)
        monkeypatch.setattr("tests.store_double.StoreDouble", lambda: admin)
        stored_accounts(swarm(monkeypatch, 3))
        monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
        monkeypatch.setenv("AGENTIHOOKS_HIVE_URL", "https://hive.invalid")
        monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
        assert scope.member() == "m1"
        asked: list[str] = []
        publish = used._nc.publish

        async def noted(subject: str, *args: Any, **options: Any) -> None:
            asked.append(subject)
            await publish(subject, *args, **options)

        monkeypatch.setattr(used._nc, "publish", noted)
        yield Hive(StoreClient(lambda: Answering(used, record_names.BUCKET, record_names.LOGIN_BUCKET)), used, asked)
    finally:
        used.close()
        hub.close()


@pytest.mark.feature("hive-never-asks-for-login-records")
def test_the_hive_list_of_a_hive_never_asks_for_the_login_records(
    hive: Hive, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(hive_cli, "redis_client", lambda: hive.client)
    monkeypatch.setattr(hive_cli, "_local_agents", lambda *_: {})
    assert hive_cli.main(["list"]) == 0
    shown = capsys.readouterr().out
    assert "name=hive-jr63" in shown and "name=hive-k7m2" in shown
    assert hive.asked
    assert hive.refusals() == ([], "")


@pytest.mark.feature("hive-never-asks-for-login-records")
@pytest.mark.parametrize("as_json", [False, True], ids=["text", "json"])
def test_the_swarm_status_of_a_hive_never_asks_for_the_login_records(
    hive: Hive, capsys: pytest.CaptureFixture[str], as_json: bool
) -> None:
    cli.cmd_status(RedisStore(hive.client), SimpleNamespace(slug="sw", json=as_json))
    assert "hive-jr63" in capsys.readouterr().out
    assert hive.asked
    assert hive.refusals() == ([], "")


@pytest.mark.feature("hive-never-asks-for-login-records")
def test_a_login_key_a_hive_asks_for_is_still_refused_by_name(hive: Hive) -> None:
    with pytest.raises(NotPermitted, match=f'permissions violation for publish to ".*{LOGIN_STREAM.lower()}"'):
        hive.client.hgetall(LOGIN_KEY)


@pytest.mark.feature("hive-never-asks-for-login-records")
@pytest.mark.parametrize("state_admin", [True], indirect=True)
def test_a_login_that_may_read_the_login_records_still_reads_them(hive: Hive) -> None:
    assert hive.client.hgetall(LOGIN_KEY)["name"] == "m1"
    assert hive.refusals()[0]


@pytest.mark.feature("hive-never-asks-for-login-records")
def test_the_registered_check_passes_and_fails_once_the_reader_asks_whatever_its_login_says(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    check = fresh_proof.CHECKS["login-records-not-asked"]
    assert check is login_records_asked.never_asked
    assert check()
    monkeypatch.setattr(records, "publishes", lambda *_: True)
    assert not check()
