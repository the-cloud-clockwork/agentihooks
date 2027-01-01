"""A record write the login's own claims do not allow is refused before anything is sent: the server never answers one,
so a close of a fix from a hive waited five seconds for it while it held the ledger lock."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events import nkey
from scripts.events.bus import StateRefused
from scripts.events.nats import Refusals
from scripts.events.nats_names import publish_rights
from scripts.inbox import record_store, records
from scripts.inbox.records import Record, Records, Step
from scripts.storage.errors import NotPermitted
from tests.store_double import StoreServer

pytestmark = pytest.mark.unit

BUCKET = "proof"
PREFIX = f"$KV.{BUCKET}."


class Connection:
    """A server that takes every message it is sent and keeps its subject."""

    max_payload = 4096
    _prefix = "$JS.API"

    def __init__(self) -> None:
        self._nc = self
        self.sent: list[str] = []

    async def request(self, subject: str, data: bytes, **options: Any) -> SimpleNamespace:
        self.sent.append(subject)
        return SimpleNamespace(data=json.dumps({"seq": len(self.sent)}).encode())

    async def publish(self, subject: str, data: bytes, **options: Any) -> None:
        self.sent.append(subject)


def credentials(pub: dict[str, Any]) -> str:
    account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)
    return nkey.creds(nkey.encode_jwt(account, user.public, "hive", {"pub": pub}), user.seed)


def store(monkeypatch: pytest.MonkeyPatch, connection: Connection, login: str | None) -> Records:
    bus: Any = SimpleNamespace(
        _config=SimpleNamespace(credentials=login), _nc=connection, _js=connection, _refusals=Refusals()
    )
    found = record_store.Answering(bus, BUCKET, run=asyncio.run)
    found._ready_for_writes = True  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(records.nats_payload, "validate", lambda *message: None)
    return found


def put(found: Records, *names: str) -> None:
    step = Step(found, read={name: Record(None, 0) for name in names})
    for name in names:
        step.put(name, b"x")
    found.commit(step)


@pytest.mark.feature("denied-record-write-sends-nothing")
@pytest.mark.parametrize(
    "pub",
    [
        {"allow": ["$JS.API.>", f"{PREFIX}mine.*"]},
        {"allow": [f"{PREFIX}>"], "deny": [f"{PREFIX}pending"]},
    ],
    ids=["no right names it", "a right is taken back"],
)
@pytest.mark.parametrize("names", [("pending",), ("mine.one", "pending")], ids=["alone", "beside one it may write"])
def test_a_write_the_claims_do_not_allow_is_refused_before_it_is_sent(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    pub: dict[str, list[str]],
    names: tuple[str, ...],
) -> None:
    connection = Connection()
    found = store(monkeypatch, connection, credentials(pub))
    with pytest.raises(NotPermitted, match=r'permissions violation for publish to "\$kv\.proof\.pending"'):
        put(found, *names)
    assert connection.sent == []
    told = [line.getMessage() for line in caplog.records if line.name == records.__name__]
    assert told == ['record write not sent: nats: permissions violation for publish to "$kv.proof.pending"']


@pytest.mark.feature("denied-record-write-sends-nothing")
def test_a_part_the_claims_do_not_allow_is_refused_before_it_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Connection()
    found = store(monkeypatch, connection, credentials({"allow": [f"{PREFIX}mine.*"]}))
    step = Step(found, fresh={"part.one": records.Write(b"x", 0, {})}, read={"mine.one": Record(None, 0)})
    step.put("mine.one", b"x")
    with pytest.raises(NotPermitted, match=r'publish to "\$kv\.proof\.part\.one"'):
        found.commit(step)
    assert connection.sent == []


@pytest.mark.feature("denied-record-write-sends-nothing")
def test_a_load_with_a_record_the_claims_do_not_allow_sends_none_of_them(monkeypatch: pytest.MonkeyPatch) -> None:
    connection = Connection()
    found = store(monkeypatch, connection, credentials({"allow": [f"{PREFIX}mine.*"]}))
    with pytest.raises(StateRefused, match=r'publish to "\$kv\.proof\.pending"'):
        found.load({"mine.one": records.Write(b"x", 0, {}), "pending": records.Write(b"x", 0, {})})
    assert connection.sent == []


@pytest.mark.feature("denied-record-write-sends-nothing")
@pytest.mark.parametrize(
    "pub",
    [
        None,
        {},
        {"allow": [f"{PREFIX}mine.*"]},
        {"allow": [f"{PREFIX}>"], "deny": [f"{PREFIX}pending"]},
        {"allow": "a text where the server reads a list"},
    ],
    ids=["no login", "no limits", "a right names it", "another right is taken back", "rights it cannot read"],
)
def test_a_write_the_claims_allow_is_sent(monkeypatch: pytest.MonkeyPatch, pub: dict[str, Any] | None) -> None:
    connection = Connection()
    put(store(monkeypatch, connection, None if pub is None else credentials(pub)), "mine.one")
    assert connection.sent == [f"{PREFIX}mine.one"]


@pytest.mark.feature("denied-record-write-sends-nothing")
def test_a_denied_batch_preserves_allowed_records_and_later_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    found = StoreServer().records()
    prefix = f"$KV.{found.bucket}."
    monkeypatch.setattr(found, "_rights", publish_rights(credentials({"allow": [f"{prefix}mine.*"]})))
    found.run(lambda step: step.put("mine.one", b"kept"))
    step = Step(found)
    step.put("mine.one", b"changed")
    step.put("pending", b"refused")
    with pytest.raises(NotPermitted, match="permissions violation"):
        found.commit(step)
    kept = found.many(["mine.one", "pending"])
    assert kept["mine.one"].value == b"kept"
    assert kept["pending"].value is None
    found.run(lambda step: step.put("mine.two", b"after"))
    assert found.many(["mine.two"])["mine.two"].value == b"after"
