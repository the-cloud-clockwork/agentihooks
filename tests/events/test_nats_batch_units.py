import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from nats.errors import ConnectionClosedError
from nats.errors import TimeoutError as BusTimeout
from nats.js.errors import APIError, NotFoundError

from scripts.events import nats_batch, nkey
from scripts.events.bus import PayloadTooLarge, StateEntry
from scripts.events.nats import NatsStateStore
from scripts.events.nats_state import ScopedStateStore

pytestmark = pytest.mark.unit


def _msg(subject: str, data: bytes | None, headers: dict[str, str] | None, seq: int) -> SimpleNamespace:
    return SimpleNamespace(
        subject=subject, data=data, headers=headers, metadata=SimpleNamespace(sequence=SimpleNamespace(stream=seq))
    )


class _Sub:
    """Hands out its messages with their number in their consumer; a None among them is one that went lost."""

    def __init__(self, messages: list[Any]):
        self.subject = "_INBOX.batch"
        self.messages = messages
        self.number = 0
        self.timeouts: list[float | None] = []
        self.unsubscribed = False

    async def next_msg(self, timeout: float | None = 1.0) -> SimpleNamespace:
        self.timeouts.append(timeout)
        while self.messages:
            found = self.messages.pop(0)
            if found is not None and "Status" in (found.headers or {}):
                return found
            self.number += 1
            if found is not None:
                found.metadata.sequence.consumer = self.number
                return found
        raise BusTimeout

    async def unsubscribe(self) -> None:
        self.unsubscribed = True


class _Client:
    """Answers every create with reply, and says the stream's leader is "lead" and holds messages up to newest."""

    def __init__(self, reply: dict[str, Any], messages: list[Any], max_payload: int = 1_000_000, newest: int = 99):
        self.reply = {"name": "reader", **reply}
        self.newest = newest
        self.infos: list[str] = []
        self.names: list[str] = []
        self.filters: list[str] = []
        self.sub = _Sub(messages)
        self.max_payload = max_payload
        self.requests: list[tuple[str, dict[str, Any], float]] = []
        self.subscribed: list[str] = []
        self.published: list[str] = []

    def new_inbox(self) -> str:
        return "_INBOX.batch"

    async def publish(self, subject: str, payload: bytes) -> None:
        self.published.append(subject)

    async def subscribe(self, subject: str) -> _Sub:
        self.subscribed.append(subject)
        self.sub.number = 0
        return self.sub

    async def request(self, subject: str, payload: bytes, timeout: float) -> SimpleNamespace:
        if ".STREAM.INFO." in subject:
            self.infos.append(subject)
            state: dict[str, Any] = {"last_seq": self.newest}
            if payload:
                self.filters.append(json.loads(payload)["subjects_filter"])
                state["subjects"] = dict.fromkeys(self.names, 1)
            held = {"state": state, "cluster": {"leader": "lead"}, "total": len(self.names)}
            return SimpleNamespace(data=json.dumps(held).encode())
        self.requests.append((subject, json.loads(payload), timeout))
        return SimpleNamespace(data=json.dumps(self.reply).encode())


def _js(client: _Client) -> Any:
    return SimpleNamespace(_nc=client, _prefix="$JS.API")


@pytest.mark.feature("bus-state-batch")
def test_last_per_subject_creates_one_last_per_subject_consumer_and_reads_what_it_counts() -> None:
    messages = [_msg("s.a", None, None, 4), _msg("s.b", b"two", {"h": "v"}, 9)]
    client = _Client({"num_pending": 1, "delivered": {"consumer_seq": 1}}, messages)
    found = asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a", "s.b", "s.a"]))
    assert client.subscribed == ["_INBOX.batch"]
    assert client.requests == [
        (
            "$JS.API.CONSUMER.CREATE.S",
            {
                "stream_name": "S",
                "config": {
                    "deliver_policy": "last_per_subject",
                    "ack_policy": "none",
                    "filter_subjects": ["s.a", "s.b"],
                    "deliver_subject": "_INBOX.batch",
                    "inactive_threshold": 1_000_000_000,
                    "mem_storage": True,
                    "num_replicas": 1,
                    "idle_heartbeat": 100_000_000,
                },
            },
            5.0,
        )
    ]
    assert found == {"s.a": nats_batch.Last(b"", {}, 4), "s.b": nats_batch.Last(b"two", {"h": "v"}, 9)}
    assert client.sub.timeouts == [5.0, 5.0]
    assert client.sub.unsubscribed


@pytest.mark.feature("bus-state-batch")
def test_last_per_subject_sends_nothing_for_no_subjects() -> None:
    client = _Client({}, [])
    assert asyncio.run(nats_batch.last_per_subject(_js(client), "S", [])) == {}
    assert (client.subscribed, client.requests, client.infos) == ([], [], [])


@pytest.mark.feature("bus-state-batch")
def test_last_per_subject_raises_the_create_error_and_unsubscribes() -> None:
    client = _Client({"error": {"code": 400, "err_code": 10003, "description": "bad"}}, [])
    with pytest.raises(APIError):
        asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a"]))
    assert client.sub.unsubscribed


def _one_message() -> _Client:
    return _Client({"num_pending": 1, "delivered": {"consumer_seq": 0}}, [_msg("s.a", b"one", None, 4)])


@pytest.mark.feature("bus-state-batch")
def test_a_removal_of_the_reader_that_cannot_be_sent_does_not_fail_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    client, asked = _one_message(), list[str]()

    async def refuse(subject: str, payload: bytes) -> None:
        asked.append(subject)
        raise ConnectionClosedError

    monkeypatch.setattr(client, "publish", refuse)
    found = asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a"]))
    assert found == {"s.a": nats_batch.Last(b"one", {}, 4)}
    assert asked == ["$JS.API.CONSUMER.DELETE.S.reader"]


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize(
    ("allow", "asked"),
    [
        (["$JS.API.CONSUMER.CREATE.>"], []),
        (["$JS.API.CONSUMER.CREATE.>", "$JS.API.CONSUMER.DELETE.S.*"], ["$JS.API.CONSUMER.DELETE.S.reader"]),
    ],
    ids=["may not", "may"],
)
def test_a_read_removes_its_reader_only_with_a_login_that_may(
    monkeypatch: pytest.MonkeyPatch, allow: list[str], asked: list[str]
) -> None:
    jwt = nkey.encode_jwt(nkey.create(nkey.ACCOUNT), "U", "reader", {"pub": {"allow": allow}})
    client = _one_message()
    monkeypatch.setattr(client, "_user_jwt_cb", jwt.encode, raising=False)
    assert list(asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a"]))) == ["s.a"]
    assert client.published == asked
    assert client.sub.unsubscribed


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("login", [b"no claims", OSError("the credentials file is gone")], ids=["no claims", "gone"])
def test_a_login_that_cannot_be_read_does_not_fail_the_read(
    monkeypatch: pytest.MonkeyPatch, login: bytes | OSError
) -> None:
    client = _one_message()
    monkeypatch.setattr(client, "_user_jwt_cb", Mock(side_effect=[login]), raising=False)
    assert list(asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a"]))) == ["s.a"]
    assert client.published == []


@pytest.mark.feature("bus-state-batch")
def test_a_page_that_fails_removes_its_reader() -> None:
    client = _Client({"num_pending": 1, "delivered": {"consumer_seq": 0}}, [])
    with pytest.raises(BusTimeout):
        asyncio.run(nats_batch.page_from(_js(client), "S", "s.>", 1, 5))
    assert client.published == ["$JS.API.CONSUMER.DELETE.S.reader"]


@pytest.mark.feature("bus-state-batch")
def test_a_page_goes_on_at_a_heartbeat_that_comes_before_its_first_message() -> None:
    """The stream begins at 7, so the server starts there and its heartbeat names 6 with nothing sent."""
    reply = {"num_pending": 1, "delivered": {"consumer_seq": 0, "stream_seq": 6}}
    client = _Client(reply, [_beat(0, 6), _msg("s.a", None, None, 7)], newest=7)
    page = asyncio.run(nats_batch.page_from(_js(client), "S", "s.>", 1, 5))
    assert page == ({"s.a": nats_batch.Last(b"", {}, 7)}, 0)


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("sent", [0, 1], ids=["none sent", "one sent with the answer"])
def test_a_page_is_over_once_all_the_leader_held_came(sent: int) -> None:
    """The second message counted was a check that expired before it was sent, so nothing follows the first."""
    reply = {"num_pending": 2 - sent, "delivered": {"consumer_seq": sent, "stream_seq": 4 * sent}}
    client = _Client(reply, [_msg("s.a", None, None, 4), _beat(1, 4)], newest=4)
    page = asyncio.run(nats_batch.page_from(_js(client), "S", "s.>", 1, 5))
    assert page == ({"s.a": nats_batch.Last(b"", {}, 4)}, 0)


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("server", ["lead", "other"])
@pytest.mark.parametrize("begin", [1, 7])
def test_a_page_ends_only_at_a_heartbeat_past_all_the_leader_held(server: str, begin: int) -> None:
    held = [_msg("s.a", None, None, 7), _beat(1, 8), _msg("s.b", None, None, 9), _beat(2, 9), _beat(2, 10)]
    client = _Client(_served_by(server, 3), [*held, _msg("s.c", None, None, 11)], newest=10)
    found, after = asyncio.run(nats_batch.page_from(_js(client), "S", "s.>", begin, 5))
    assert ([*found], after) == (["s.a", "s.b"], 0)
    assert [message.subject for message in client.sub.messages] == ["s.c"]


@pytest.mark.feature("bus-state-batch")
def test_headers_up_to_a_mark_are_the_last_ones_sent_before_it() -> None:
    sent = [_msg("s.a", None, None, 1), _msg("s.b", None, None, 2), _msg("s.a", None, {"h": "new"}, 3)]
    client = _Client({}, [*sent, _msg("mark", None, None, 4), _msg("s.c", None, None, 5)])
    found = asyncio.run(nats_batch.headers_up_to(_js(client), "S", ["s.*"], "mark"))
    assert found == {"s.a": nats_batch.Last(b"", {"h": "new"}, 3), "s.b": nats_batch.Last(b"", {}, 2)}
    assert client.requests[0][1]["config"]["filter_subjects"] == ["s.*", "mark"]
    assert client.sub.unsubscribed


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("end", [[], [None, _msg("mark", None, None, 3)]], ids=["no mark came", "one went lost"])
def test_headers_up_to_a_mark_never_answer_with_less(end: list[Any]) -> None:
    client = _Client({}, [_msg("s.a", None, None, 1), *end])
    with pytest.raises(BusTimeout):
        asyncio.run(nats_batch.headers_up_to(_js(client), "S", ["s.*"], "mark"))
    assert client.sub.unsubscribed


@pytest.mark.feature("bus-state-batch")
def test_last_per_subject_fails_when_a_message_went_lost() -> None:
    messages = [_msg("s.a", b"one", None, 1), None, _msg("s.a", b"two", None, 3)]
    client = _Client({"num_pending": 2, "delivered": {"consumer_seq": 0}}, messages)
    with pytest.raises(BusTimeout):
        asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a", "s.b"]))
    assert client.sub.unsubscribed
    assert client.published == ["$JS.API.CONSUMER.DELETE.S.reader"]


@pytest.mark.feature("bus-state-batch")
def test_last_per_subject_refuses_a_create_over_the_payload_limit() -> None:
    client = _Client({}, [], max_payload=64)
    with pytest.raises(PayloadTooLarge, match=r"^\$JS\.API\.CONSUMER\.CREATE\.S: payload"):
        asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s." + "x" * 80]))
    assert client.requests == []
    assert client.sub.unsubscribed


@pytest.mark.feature("bus-state-batch")
def test_last_per_subject_pages_subjects_over_the_payload_limit_into_consumers_that_each_fit() -> None:
    limit = len(nats_batch._body("S", ["s.a", "s.b", "s.c"], "_INBOX.batch"))  # pyright: ignore[reportPrivateUsage]
    messages = [_msg("s.a", b"one", None, 4), _msg("s.d", b"three", None, 7)]
    client = _Client({"num_pending": 1, "delivered": {"consumer_seq": 0}}, messages, max_payload=limit)
    found = asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a", "s.b", "s.c", "s.d"]))
    filters = [request[1]["config"]["filter_subjects"] for request in client.requests]
    assert filters == [["s.a", "s.b", "s.c"], ["s.d"]]
    assert all(len(json.dumps(request[1]).encode()) <= limit for request in client.requests)
    assert client.subscribed == ["_INBOX.batch", "_INBOX.batch"]
    assert found == {"s.a": nats_batch.Last(b"one", {}, 4), "s.d": nats_batch.Last(b"three", {}, 7)}
    roomy = _Client({"num_pending": 0, "delivered": {"consumer_seq": 0}}, [], max_payload=limit + 4)
    asyncio.run(nats_batch.last_per_subject(_js(roomy), "S", ["s.a", "s.b", "s.c", "s.d"]))
    assert [request[1]["config"]["filter_subjects"] for request in roomy.requests] == [["s.a", "s.b", "s.c"], ["s.d"]]
    rated = _Client({"num_pending": 0, "delivered": {"consumer_seq": 0}}, [], max_payload=limit + 20)
    asyncio.run(nats_batch.last_per_subject(_js(rated), "S", ["s.a", "s.b", "s.c", "s.d"], rate=1 << 20))
    assert [request[1]["config"]["filter_subjects"] for request in rated.requests] == [["s.a", "s.b"], ["s.c", "s.d"]]
    assert {request[1]["config"]["rate_limit_bps"] for request in rated.requests} == {8 << 20}
    assert client.sub.unsubscribed


@pytest.mark.feature("bus-state-batch")
def test_last_per_subject_reads_more_than_wide_subjects_through_one_wildcard_and_keeps_only_the_asked() -> None:
    asked = [f"$KV.names.k{index}" for index in range(nats_batch.WIDE + 1)]
    messages = [_msg("$KV.names.k0", b"zero", None, 1), _msg("$KV.names.other", b"x", None, 2)]
    client = _Client({"num_pending": 2, "delivered": {"consumer_seq": 0}}, messages, max_payload=1024)
    found = asyncio.run(nats_batch.last_per_subject(_js(client), "KV_names", asked))
    assert [request[1]["config"]["filter_subjects"] for request in client.requests] == [["$KV.names.>"]]
    assert found == {"$KV.names.k0": nats_batch.Last(b"zero", {}, 1)}
    assert client.sub.unsubscribed
    named = _Client({"num_pending": 0, "delivered": {"consumer_seq": 0}}, [])
    assert asyncio.run(nats_batch.last_per_subject(_js(named), "KV_names", asked[:-1])) == {}
    assert [request[1]["config"]["filter_subjects"] for request in named.requests] == [asked[:-1]]


@pytest.mark.feature("bus-state-batch")
def test_a_paced_reader_confirms_what_it_is_asked_to_and_waits_no_longer_for_heartbeats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = iter([100.0, 101.0, 103.0, 110.0])
    monkeypatch.setattr(nats_batch, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    control = {"Status": "100"}
    messages = [
        SimpleNamespace(reply="$JS.FC.KV_S.c.1", headers=control),
        SimpleNamespace(reply="", headers=control),
        SimpleNamespace(reply="", headers={**control, "Nats-Consumer-Stalled": "$JS.FC.KV_S.c.2"}),
        _msg("s.a", b"one", None, 4),
    ]
    client = _Client({"num_pending": 1, "delivered": {"consumer_seq": 0}}, messages)
    found = asyncio.run(nats_batch.last_per_subject(_js(client), "KV_S", ["s.a"], paced=True))
    assert found == {"s.a": nats_batch.Last(b"one", {}, 4)}
    assert client.published == ["$JS.FC.KV_S.c.1", "$JS.FC.KV_S.c.2", "$JS.API.CONSUMER.DELETE.KV_S.reader"]
    assert client.sub.timeouts == [5.0, 4.0, 2.0, 0.001]
    config = client.requests[0][1]["config"]
    assert config["flow_control"] and config["idle_heartbeat"] == 100_000_000


def _beat(sent: int, passed: int, **more: str) -> SimpleNamespace:
    said = {"Status": "100", "Nats-Last-Consumer": str(sent), "Nats-Last-Stream": str(passed)}
    return SimpleNamespace(reply="", headers={**said, **more})


@pytest.mark.feature("bus-state-batch")
def test_a_listing_ends_at_a_heartbeat_that_says_all_was_received_and_at_no_other() -> None:
    stalled = _beat(1, 9, **{"Nats-Consumer-Stalled": "$JS.FC.KV_S.c.1"})
    messages = [_beat(0, 0), _msg("s.a", b"one", None, 4), _beat(1, 4), stalled, _beat(2, 9)]
    messages += [_msg("s.b", b"two", None, 5), _beat(2, 5), _beat(2, 9)]
    client = _Client({"num_pending": 3, "delivered": {"consumer_seq": 0, "stream_seq": 0}}, messages, newest=9)
    found, asked = _asked_of_leader(client, ["s.a", "s.b", "s.d"], paced=True)
    assert found == {"s.a": nats_batch.Last(b"one", {}, 4), "s.b": nats_batch.Last(b"two", {}, 5)}
    assert asked == ["s.d"]
    assert client.sub.unsubscribed


@pytest.mark.feature("bus-state-batch")
def test_a_listing_goes_on_at_a_heartbeat_before_all_the_leader_held() -> None:
    """The server pauses at a counted message that is gone and names its place, though others are left."""
    messages = [_msg("s.a", b"one", None, 4), _beat(1, 7), _msg("s.b", b"two", None, 9), _beat(2, 9)]
    client = _Client({"num_pending": 3, "delivered": {"consumer_seq": 0, "stream_seq": 0}}, messages, newest=9)
    found, _ = _asked_of_leader(client, ["s.a", "s.b", "s.d"])
    assert found == {"s.a": nats_batch.Last(b"one", {}, 4), "s.b": nats_batch.Last(b"two", {}, 9)}


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("last", [4, 9])
def test_a_counted_key_that_never_came_is_asked_of_the_leader(last: int) -> None:
    """It ended its life, as s.d, or was written again and is sent after the heartbeat, as s.c."""
    client = _Client(_served_by("lead", 3), [_msg("s.a", b"one", None, last), _beat(1, 9)], newest=9)
    found, asked = _asked_of_leader(client, ["s.a", "s.c", "s.d"])
    assert found == {"s.a": nats_batch.Last(b"one", {}, last), "s.c": nats_batch.Last(b"held", {"h": "v"}, 12)}
    assert asked == ["s.c", "s.d"]


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("beats", [[_beat(0, 0)] * 2, [_msg("s.a", b"one", None, 4), _beat(1, 4)]])
def test_a_heartbeat_that_names_the_last_message_received_ends_no_listing(beats: list[Any]) -> None:
    client = _Client({"num_pending": 2, "delivered": {"consumer_seq": 0, "stream_seq": 0}}, [*beats])
    with pytest.raises(BusTimeout):
        asyncio.run(nats_batch.last_per_subject(_js(client), "KV_S", ["s.a", "s.b"], paced=True))
    assert client.sub.unsubscribed


def _served_by(server: str, pending: int) -> dict[str, Any]:
    return {"num_pending": pending, "delivered": {"consumer_seq": 0, "stream_seq": 0}, "cluster": {"leader": server}}


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("paced", [False, True])
def test_a_server_behind_the_leader_is_read_until_it_holds_what_the_leader_held(paced: bool) -> None:
    messages = [_msg("s.a", b"old", None, 4), _beat(1, 4), _beat(1, 8), _msg("s.a", b"new", None, 9)]
    client = _Client(_served_by("other", 1), [*messages, _msg("s.a", b"later", None, 10)], newest=9)
    found = asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a"], paced=paced))
    assert found == {"s.a": nats_batch.Last(b"new", {}, 9)}
    assert client.infos == ["$JS.API.STREAM.INFO.S"]


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("pending", [0, 1, 2])
def test_a_server_behind_the_leader_shows_by_a_heartbeat_that_nothing_newer_is_left(pending: int) -> None:
    held = [_msg("s.a", b"one", None, 4)] if pending else []
    beats = [_beat(len(held), 8), _beat(len(held), 9)]
    client = _Client(_served_by("other", pending), [*held, *beats, _msg("s.a", b"later", None, 10)], newest=9)
    found, asked = _asked_of_leader(client, ["s.a", "s.b"])
    assert found == ({"s.a": nats_batch.Last(b"one", {}, 4)} if pending else {})
    assert asked == (["s.b"] if pending == 2 else [])
    assert [message.data for message in client.sub.messages] == [b"later"]


@pytest.mark.feature("bus-state-batch")
def test_a_server_that_stays_behind_the_leader_fails_the_read() -> None:
    client = _Client(_served_by("other", 1), [_msg("s.a", b"old", None, 4), _beat(1, 4), _beat(1, 8)], newest=9)
    with pytest.raises(BusTimeout):
        asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a"]))
    assert client.sub.unsubscribed


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("reply", [_served_by("lead", 1), {"num_pending": 1, "delivered": {"consumer_seq": 0}}])
def test_the_leader_and_a_server_alone_are_read_with_no_wait(reply: dict[str, Any]) -> None:
    client = _Client(reply, [_msg("s.a", b"one", None, 4)], newest=9)
    found = asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a", "s.b"]))
    assert found == {"s.a": nats_batch.Last(b"one", {}, 4)}


def _asked_of_leader(client: _Client, subjects: list[str], **how: bool) -> tuple[dict[str, nats_batch.Last], list[str]]:
    """Reads subjects and gives the answer and the subjects the leader was asked for. The leader holds only s.c."""
    asked: list[str] = []

    async def get_msg(stream: str, subject: str) -> SimpleNamespace:
        asked.append(subject)
        if subject != "s.c":
            raise NotFoundError(code=404, err_code=10037)
        return SimpleNamespace(data=b"held", headers={"h": "v"}, seq=12)

    js = _js(client)
    js.get_msg = get_msg
    return asyncio.run(nats_batch.last_per_subject(js, "S", subjects, **how)), asked


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize(("headers_only", "data"), [(False, b"held"), (True, b"")])
@pytest.mark.parametrize(
    ("server", "messages"),
    [
        ("lead", [_msg("s.a", None, None, 4), _msg("s.a", None, None, 10)]),
        ("lead", [_msg("s.a", None, None, 4), _msg("s.b", None, None, 10)]),
        ("other", [_msg("s.a", None, None, 4), _msg("s.a", None, None, 9)]),
    ],
    ids=["a key written again", "a new key", "a server behind"],
)
def test_keys_missing_after_a_write_during_the_read_are_asked_of_the_leader(
    server: str, messages: list[Any], headers_only: bool, data: bytes
) -> None:
    client = _Client(_served_by(server, 2), [*messages], newest=9)
    found, asked = _asked_of_leader(client, ["s.a", "s.b", "s.c", "s.d"], headers_only=headers_only)
    assert found.pop("s.c") == nats_batch.Last(data, {"h": "v"}, 12)
    assert found == {
        message.subject: nats_batch.Last(b"", {}, message.metadata.sequence.stream) for message in messages
    }
    assert asked == [subject for subject in ("s.b", "s.c", "s.d") if subject not in found]


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("wildcard", ["s.>", "s.*"])
def test_a_listing_asks_the_leader_for_no_wildcard(wildcard: str) -> None:
    client = _Client(_served_by("lead", 1), [_msg("s.a", None, None, 10)], newest=9)
    assert _asked_of_leader(client, [wildcard]) == ({"s.a": nats_batch.Last(b"", {}, 10)}, [])


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize(("headers_only", "data"), [(False, b"held"), (True, b"")])
@pytest.mark.parametrize("wildcard", ["s.>", "s.*"])
def test_a_listing_reads_the_names_it_lacks_from_the_leader_after_a_write_during_it(
    wildcard: str, headers_only: bool, data: bytes
) -> None:
    client = _Client(_served_by("lead", 1), [_msg("s.a", None, None, 10)], newest=9)
    client.names = ["s.a", "s.c", "s.d"]
    found, asked = _asked_of_leader(client, [wildcard], headers_only=headers_only)
    assert found == {"s.a": nats_batch.Last(b"", {}, 10), "s.c": nats_batch.Last(data, {"h": "v"}, 12)}
    assert (client.filters, asked) == ([wildcard], ["s.c", "s.d"])


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize(("written", "filters"), [(9, []), (10, ["s.>"])], ids=["no write", "a write"])
def test_a_listing_that_lacks_nothing_reads_nothing_again(written: int, filters: list[str]) -> None:
    client = _Client(_served_by("lead", 1), [_msg("s.a", None, None, written)], newest=9)
    client.names = ["s.a"] if written == 10 else ["s.a", "s.c"]
    assert _asked_of_leader(client, ["s.>"]) == ({"s.a": nats_batch.Last(b"", {}, written)}, [])
    assert client.filters == filters


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("written", [9, 10])
def test_missing_keys_are_asked_of_the_leader_only_after_a_write_during_the_read(written: int) -> None:
    client = _Client(_served_by("lead", 1), [_msg("s.a", None, None, written)], newest=9)
    found, asked = _asked_of_leader(client, ["s.a", "s.d"])
    assert found == {"s.a": nats_batch.Last(b"", {}, written)}
    assert asked == (["s.d"] if written == 10 else [])


@pytest.mark.feature("bus-state-batch")
def test_a_stream_that_cannot_be_asked_for_its_last_sequence_fails_the_read(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Client(_served_by("lead", 0), [])

    async def refused(subject: str, payload: bytes, timeout: float) -> SimpleNamespace:
        assert timeout == 5.0
        error = {"code": 404, "err_code": 10059, "description": "stream not found"}
        return SimpleNamespace(data=json.dumps({"error": error}).encode())

    monkeypatch.setattr(client, "request", refused)
    with pytest.raises(NotFoundError):
        asyncio.run(nats_batch.last_per_subject(_js(client), "S", ["s.a"]))
    assert client.subscribed == []


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("unled", [1, 49, 50])
def test_an_answer_that_names_no_leader_is_asked_for_again_for_five_seconds(
    monkeypatch: pytest.MonkeyPatch, unled: int
) -> None:
    client, waits = _Client({}, []), list[float]()

    async def electing(subject: str, payload: bytes, timeout: float) -> SimpleNamespace:
        led = len(waits) >= unled
        info = {"state": {"last_seq": 9 if led else 3}, "cluster": {"name": "c", **({"leader": "lead"} if led else {})}}
        return SimpleNamespace(data=json.dumps(info).encode())

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    monkeypatch.setattr(client, "request", electing)
    monkeypatch.setattr(nats_batch.asyncio, "sleep", sleep)
    if unled < 50:
        assert asyncio.run(nats_batch.newest(_js(client), "S")) == (9, "lead")
    else:
        with pytest.raises(BusTimeout):
            asyncio.run(nats_batch.newest(_js(client), "S"))
    assert waits == [0.1] * unled


@pytest.mark.feature("bus-state-batch")
def test_headers_up_to_a_mark_wait_for_the_mark_past_a_heartbeat() -> None:
    client = _Client({}, [_msg("s.a", None, None, 1), _beat(1, 9), _msg("mark", None, None, 2)])
    found = asyncio.run(nats_batch.headers_up_to(_js(client), "S", ["s.*"], "mark"))
    assert found == {"s.a": nats_batch.Last(b"", {}, 1)}


@pytest.mark.feature("bus-state-batch")
def test_shared_is_the_token_prefix_every_subject_extends() -> None:
    assert nats_batch._shared(["$KV.n.a.b", "$KV.n.a", "$KV.n.c"]) == "$KV.n"  # pyright: ignore[reportPrivateUsage]
    assert nats_batch._shared(["a.b", "c.d"]) == ""  # pyright: ignore[reportPrivateUsage]
    assert nats_batch._shared(["a.b"]) == "a"  # pyright: ignore[reportPrivateUsage]


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("few", [2, 3])
def test_read_entries_keeps_key_order_and_reads_deleted_or_missing_keys_as_none(
    monkeypatch: pytest.MonkeyPatch, few: int
) -> None:
    js = _js(_Client({}, []))
    asked: list[list[Any]] = []
    decoded: list[tuple[Any, bytes]] = []

    held = {
        "p.a": nats_batch.Last(b"one", {}, 3),
        "p.gone": nats_batch.Last(b"", {"KV-Operation": "DEL"}, 5),
    }

    async def last(seen: Any, stream: str, subjects: list[str]) -> dict[str, nats_batch.Last]:
        asked.append([seen, stream, *subjects])
        return held

    async def each(seen: Any, stream: str, subjects: list[str]) -> list[nats_batch.Last | None]:
        asked.append(["leader", seen, stream, *subjects])
        return [held.get(subject) for subject in subjects]

    async def chunk(key: str) -> bytes:
        return b""

    async def decode(reader: Any, data: bytes) -> bytes:
        decoded.append((reader, data))
        return data.upper()

    monkeypatch.setattr(nats_batch, "last_per_subject", last)
    monkeypatch.setattr(nats_batch, "one_by_one", each)
    monkeypatch.setattr(nats_batch, "READERS", few)
    monkeypatch.setattr(nats_batch.nats_payload, "decode", decode)
    keys = ["a", "missing", "gone", "a"]
    entries = asyncio.run(nats_batch.read_entries(js, "S", keys, lambda key: f"p.{key}", chunk, lambda m: m.seq * 10))
    entry = StateEntry(key="a", value=b"ONE", revision=30)
    assert entries == [entry, None, None, entry]
    names = ["p.a", "p.missing", "p.gone"]
    assert asked == ([["leader", js, "S", *names]] if few == 3 else [[js, "S", *names, "p.a"]])
    assert decoded == [(chunk, b"one")]


def _wiring(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    calls: list[tuple[Any, ...]] = []

    def read(*args: Any) -> str:
        calls.append(args)
        return "read"

    monkeypatch.setattr(nats_batch, "read_entries", read)
    return calls


def _loop() -> Any:
    return SimpleNamespace(run=lambda work: [work])


@pytest.mark.feature("bus-state-batch")
def test_the_key_value_store_reads_many_keys_through_its_bucket_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _wiring(monkeypatch)
    store = object.__new__(NatsStateStore)
    js: Any = "js"
    store._loop, store._js, store._bucket = _loop(), js, "names"
    assert store.get_many(["k"]) == ["read"]
    assert calls == [("js", "KV_names", ["k"], store._kv_subject, store._read_chunk, store._last_revision)]
    assert store._kv_subject("alias.x") == "$KV.names.alias.x"
    assert NatsStateStore._last_revision(nats_batch.Last(b"", {}, 7)) == 7


@pytest.mark.feature("bus-state-batch")
def test_the_scoped_store_reads_many_keys_through_its_swarm_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _wiring(monkeypatch)
    store = object.__new__(ScopedStateStore)
    root: Any = SimpleNamespace(_js="js", _loop=_loop())
    store._root, store._stream = root, "STATE"
    assert store.get_many(["k"]) == ["read"]
    assert calls == [("js", "STATE", ["k"], store._subject, store._read_chunk, store._revision)]
