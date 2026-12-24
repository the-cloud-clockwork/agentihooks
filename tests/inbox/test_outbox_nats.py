"""A send while a real NATS server stops answering, at each point of its way, and the replay after it."""

import json
import os
import secrets
import select
import signal
import socket
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events import state
from scripts.inbox import channel, cli, outbox, records
from scripts.inbox.pool import MasterPool
from scripts.inbox.seats import SeatRegistry
from scripts.inbox.store import InboxStore
from scripts.swarm import name_state
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.events.nats_server import running
from tests.inbox.records_backend import opened


class Server:
    """A nats-server that can stop answering while its connections stay open."""

    def __init__(self, url: str, pid: int) -> None:
        self.url, self.pid = url, pid

    def stall(self) -> None:
        """Return once every thread has stopped; the stop stays readable for a second stall before an answer."""
        os.kill(self.pid, signal.SIGSTOP)
        os.waitid(os.P_PID, self.pid, os.WSTOPPED | os.WEXITED | os.WNOWAIT)

    def answer(self) -> None:
        os.kill(self.pid, signal.SIGCONT)


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Server]:
    store = tmp_path_factory.mktemp("outbox") / "nats"
    with running(store) as url:
        [ports] = Path(f"{store}-ports").glob("*.ports")
        found = Server(url, int(ports.stem.rpartition("_")[2]))
        try:
            yield found
        finally:
            found.answer()


@pytest.fixture(params=["records", "redis"])
def client(request: pytest.FixtureRequest, server: Server, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """The swarm's keys in NATS or still in Redis; the names are in NATS and every send rings there in both."""
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", server.url)
    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "names")
    monkeypatch.setattr(name_state, "_OPENED", {})
    monkeypatch.setattr(records, "COMMIT_S", 0.5)
    monkeypatch.setattr(cli, "registered_name", lambda: "")
    monkeypatch.setattr(
        "scripts.inbox.addresses.get_active_sessions",
        lambda **_: {"sess-a": {"name": "alice"}, "sess-b": {"name": "bob"}},
    )
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "alice")
    if request.param == "redis":
        import fakeredis

        redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
        monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: redis)
        yield redis
        return
    with opened(server.url, f"outbox-{secrets.token_hex(8)}") as found:
        monkeypatch.setattr("scripts.swarm.store.redis_client", lambda environ=None: found)
        yield found


@pytest.fixture
def stall(server: Server) -> Iterator[Server]:
    yield server
    server.answer()


def send(*argv: str) -> str:
    """What became of the command: its exit code, or the error that left it."""
    try:
        return str(cli.main([*argv]))
    except Exception as error:
        return type(error).__name__


def queued() -> list[str]:
    lines = outbox.path().read_text().splitlines() if outbox.path().exists() else []
    return [json.loads(line)["args"]["text"] for line in lines]


def texts(client: Any, address: str) -> list[str]:
    return [item.text for item in InboxStore(client).inbox(address)]


def before(target: Any, name: str, act: Callable[[], None], patch: pytest.MonkeyPatch) -> None:
    """Run act once, just before target.name is called."""
    held, pending = getattr(target, name), [act]

    def called(*args: Any, **kwargs: Any) -> Any:
        if pending:
            pending.pop()()
        return held(*args, **kwargs)

    patch.setattr(target, name, called)


def writes(client: Any, act: Callable[[], None], patch: pytest.MonkeyPatch, landed: bool) -> None:
    """Run act once, just before the message is stored, or just after with landed."""
    store, commit, pending = client.store.records, client.store.records.commit, [act]

    def committing(step: Any) -> None:
        due = bool(pending) and any(b"hello" in (write.value or b"") for write in step.writes.values())
        if due and not landed:
            pending.pop()()
        commit(step)
        if due and landed:
            pending.pop()()

    patch.setattr(store, "commit", committing)


@pytest.mark.feature("inbox-outbox-nats-stall")
def test_a_send_is_kept_when_the_names_stop_answering_and_arrives_once_in_order(
    client: Any, stall: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipient = SeatRegistry.recipient

    def answered(self: SeatRegistry, address: str) -> str:
        found = recipient(self, address)
        stall.stall()
        return found

    monkeypatch.setattr(SeatRegistry, "recipient", answered)
    outcome = send("send", "bob", "hello"), send("send", "bob", "later")
    monkeypatch.setattr(SeatRegistry, "recipient", recipient)
    held = queued()
    for _ in range(4):
        outbox.flush(InboxStore(client))
    kept = queued()
    stall.answer()
    outbox.flush(InboxStore(client))
    assert (outcome, held, kept, texts(client, "bob"), queued(), outbox.skipped_path().exists()) == (
        ("0", "0"), ["hello", "later"], ["hello", "later"], ["hello", "later"], [], False,
    )  # fmt: skip


@pytest.mark.feature("inbox-outbox-nats-stall")
@pytest.mark.parametrize("client", ["records"], indirect=True)
@pytest.mark.parametrize("landed", [False, True])
def test_a_send_whose_store_write_goes_unanswered_arrives_once(
    client: Any, stall: Server, monkeypatch: pytest.MonkeyPatch, landed: bool
) -> None:
    writes(client, stall.stall, monkeypatch, landed)
    outcome = send("send", "bob", "hello"), send("send", "bob", "later")
    held = queued()
    stall.answer()
    outbox.flush(InboxStore(client))
    outbox.flush(InboxStore(client))
    expected = ["later"] if landed else ["hello", "later"]
    assert (outcome, held, texts(client, "bob"), queued()) == (("0", "0"), expected, ["hello", "later"], [])


@pytest.mark.feature("inbox-outbox-nats-stall")
@pytest.mark.parametrize("client", ["records"], indirect=True)
def test_a_pooled_send_that_landed_before_the_stall_is_delivered_once(
    client: Any, stall: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = RedisStore(client)
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=1))
    for name, seat in (("sw-master-1", "master@sw"), ("sw-master-2", "master-2@sw")):
        store.put_agent("sw", AgentRecord(name, "master", "master", seat=seat, state="working"))
        store.seats.occupy(seat, name, at=1)
    before(MasterPool, "distribute", stall.stall, monkeypatch)
    outcome = send("send", "master@sw", "hello")
    held = queued()
    stall.answer()
    outbox.flush(InboxStore(client))
    found = [*texts(client, "master@sw"), *texts(client, "master-2@sw")]
    assert (outcome, held, found, queued()) == ("0", ["hello"], ["hello"], [])


@pytest.mark.feature("inbox-outbox-nats-stall")
@pytest.mark.parametrize("client", ["records"], indirect=True)
@pytest.mark.parametrize("landed", [False, True])
def test_an_answer_of_the_reply_tool_is_kept_and_arrives_once(
    client: Any, stall: Server, monkeypatch: pytest.MonkeyPatch, landed: bool
) -> None:
    asked = InboxStore(client).send("alice", "bob", "a question").id
    writes(client, stall.stall, monkeypatch, landed)
    try:
        outcome = channel.answer(InboxStore(client), "bob", asked, "hello")
    except Exception as error:
        outcome = type(error).__name__
    held = queued()
    stall.answer()
    outbox.flush(InboxStore(client))
    assert (outcome.partition(" ")[0], held, texts(client, "alice"), queued()) == (
        "queued", ["hello"], ["hello"], [],
    )  # fmt: skip
    assert InboxStore(client).get(asked).state == "done"


@pytest.mark.feature("inbox-outbox-nats-stall")
def test_a_stopped_server_runs_no_thread_and_greets_no_one(stall: Server) -> None:
    port, awake, greeted = int(stall.url.rpartition(":")[2]), 0, 0
    for _ in range(200):
        stall.stall()
        stats = [stat.read_text() for stat in Path(f"/proc/{stall.pid}/task").glob("*/stat")]
        awake += any(stat.rpartition(")")[2].split()[0] != "T" for stat in stats)
        with socket.create_connection(("127.0.0.1", port), timeout=10) as caller:
            greeted += bool(select.select([caller], [], [], 0.005)[0])
            stall.answer()
            assert caller.recv(4096).startswith(b"INFO ")
    assert (awake, greeted) == (0, 0)
