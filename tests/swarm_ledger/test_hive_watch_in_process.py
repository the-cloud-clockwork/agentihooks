"""A ledger watch on a remote host, such as a hive worker, reads the ledger in process over the shared database as every
other non browser read does, so it fetches no agent token and sends the hive member's Redis login no command its ACL
refuses."""

import sys
import types
import uuid
from collections.abc import Callable, Iterator
from typing import Any
from unittest.mock import patch

import pytest

from scripts.hive import auth
from scripts.swarm.keyspace import ROOT
from scripts.swarm_ledger import storage, watch_ledger
from tests.hive import member_login as rights

NAME = "engineer@323133-0901"
OTHER = "engineer@323133-0902"
MASTER = "master@323133-0001"
PARTS = {
    *("_meta.rev", "_meta.events", "_meta.events_trimmed", "_meta.members", "_meta.seed_error", "_meta.warnings"),
    "chat_instructions",
}
CONTENT = {
    "title": "Hive watch",
    "overview": "o",
    "phases": [{"title": "Watch", "description": "d"}, {"title": "Read", "description": "d"}],
}
READS = frozenset({"GET", "HGET", "HMGET", "HGETALL", "HEXISTS", "EXISTS", "SMEMBERS", "SISMEMBER", "MGET", "TTL"})
CREDENTIAL_STORE = f"{auth.PREFIX}:state:credentials:current"


class Stopped(Exception):
    """Ends the watch from its pause, since a watch runs until it is stopped."""


def member_login(server: Any, admin: Any, member_id: str) -> Any:
    """A Redis login holding the hive member grant; fakeredis drops %R~ selectors, so reads of the swarm keyspace
    the grant allows go through the admin login and every other command meets the member ACL."""
    import fakeredis

    class Member(fakeredis.FakeRedis):
        def execute_command(self, *args: Any, **options: Any) -> Any:
            if str(args[0]).upper() in READS and len(args) > 1 and str(args[1]).startswith(f"{ROOT}:"):
                return admin.execute_command(*args, **options)
            return super().execute_command(*args, **options)

    user = f"hive-{member_id}"
    admin.acl_setuser(
        user,
        enabled=True,
        nopass=True,
        reset=True,
        categories=rights.CATEGORIES,
        keys=rights.keys(member_id),
        channels=rights.CHANNELS,
    )
    login = Member(server=server, decode_responses=True, username=user)
    login.auth("", username=user)
    return login


def comment(slug: str, comment_id: str, text: str, phase: str = "p1") -> None:
    """An operator comment on one of the ledger's phases, written to the shared ledger store; a later comment by the
    same author on the same phase amends this one, so each new event goes on a phase of its own."""
    _, rejected = storage.default().apply_ops(
        slug,
        ops=[{"op": "add", "id": comment_id, "by": "operator", "thread": f"phases/{phase}/comments", "text": text}],
    )
    assert rejected == []


@pytest.fixture
def hive(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """A hive agent with no agent token whose process Redis is the hive member login, on a ledger of its own in the
    shared ledger store, with its ledger server address pointing at no server."""
    import fakeredis

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    grant = auth.mint(admin, "member")
    member = member_login(server, admin, grant["id"])
    slug = f"hive-watch-{uuid.uuid4().hex[:8]}"
    storage.default().create(slug, CONTENT)
    for name in (
        "AGENTIHOOKS_LEDGER_AGENT_TOKEN",
        "SWARM_SECRET",
        "AGENTIHOOKS_CONTROLLER_CREDENTIAL",
        "AGENTIHOOKS_HOSTED_LEDGER_URL",
        "LEDGER_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "distributed")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", slug)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", NAME)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL", grant["ledger_credential"])
    monkeypatch.setenv("SWARM_URL", "http://127.0.0.1:9")
    with (
        patch("scripts.swarm.store.shared_client", return_value=None),
        patch("scripts.swarm.store.redis_client", return_value=member),
    ):
        yield {"slug": slug, "member": member}


def watched(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    slug: str,
    between: Callable[[], None],
    *flags: str,
) -> tuple[str, list[float]]:
    """What a watch since revision zero, of every event unless flags say otherwise, prints over two reads, and the
    pauses it took; between runs at the first pause."""
    pauses: list[float] = []

    def pause(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) > 1:
            raise Stopped
        between()

    monkeypatch.setattr(watch_ledger, "time", types.SimpleNamespace(sleep=pause))
    monkeypatch.setattr(
        sys,
        "argv",
        ["watch_ledger.py", slug, "--since-rev", "0", "--interval", "7", *(flags or ("--as", NAME, "--all"))],
    )
    capsys.readouterr()
    with pytest.raises(Stopped):
        watch_ledger.main()
    return capsys.readouterr().out, pauses


@pytest.mark.feature("hive-watch-in-process")
def test_a_hive_watch_prints_operator_events_while_its_member_login_cannot_read_the_credential_store(
    hive: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from redis.exceptions import NoPermissionError

    with pytest.raises(NoPermissionError):
        hive["member"].hget(CREDENTIAL_STORE, "probe")
    comment(hive["slug"], "c-first", "first word")

    out, pauses = watched(monkeypatch, capsys, hive["slug"], lambda: None)

    assert out.startswith(f"WATCHING ledger {hive['slug']} rev ")
    assert out.count("[c-first]") == 1
    assert "OPERATOR rev=" in out and '"first word"' in out
    assert "WARNING ledger stream" not in out
    assert pauses == [7.0, 7.0]


@pytest.mark.feature("hive-watch-in-process")
def test_a_hive_watch_prints_an_event_written_between_its_reads_once(
    hive: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    comment(hive["slug"], "c-first", "first word")

    out, pauses = watched(
        monkeypatch, capsys, hive["slug"], lambda: comment(hive["slug"], "c-second", "second word", "p2")
    )

    assert (out.count("[c-first]"), out.count("[c-second]")) == (1, 1), (pauses, out)
    assert out.index("[c-first]") < out.index("[c-second]")


@pytest.mark.feature("hive-watch-in-process")
def test_a_remote_watch_takes_no_credentials_and_a_local_watch_follows_the_ledger_server_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fetched: list[str] = []
    polls: list[str] = []
    opened: list[tuple[str, float]] = []

    class Refused(Exception):
        """The ledger server refusing a stream, so the test sees the request without a server."""

    def fetch(slug: str) -> dict[str, str]:
        fetched.append(slug)
        return {"X-Ledger-Token": f"for {slug}"}

    def polled(slug: str) -> Iterator[tuple[str, Any, None]]:
        polls.append(slug)
        yield "snapshot", {"ledger": {"slug": slug}}, None

    def urlopen(request: Any, timeout: float) -> Any:
        opened.append((request.full_url, timeout))
        raise Refused

    monkeypatch.setitem(sys.modules, "ledger", types.SimpleNamespace(credentials=fetch))
    monkeypatch.setattr(watch_ledger, "polled", polled)
    monkeypatch.setattr(watch_ledger.ledger_link, "remote", lambda environ=None, slug="": slug == "far")
    monkeypatch.setattr(watch_ledger.ledger_link, "base", lambda: "http://h:1")
    monkeypatch.setattr(watch_ledger.ledger_link, "urlopen", urlopen)

    assert watch_ledger.credentials("far") == {}
    assert fetched == []
    assert watch_ledger.credentials("near") == {"X-Ledger-Token": "for near"}
    assert fetched == ["near"]

    assert list(watch_ledger.stream("far", None, {})) == [("snapshot", {"ledger": {"slug": "far"}}, None)]
    assert polls == ["far"]
    assert opened == []

    with pytest.raises(Refused):
        next(watch_ledger.stream("near", "c2", {"X-Ledger-Token": "kept"}))
    assert opened == [("http://h:1/api/v1/ledgers/near/events", watch_ledger.STREAM_TIMEOUT_S)]
    assert polls == ["far"]
    assert fetched == ["near"]


def polls(count: int, watch: watch_ledger.Watch) -> None:
    """Hand the watch the frames of count in process polls."""
    for _ in range(count):
        for name, data, _ in watch_ledger.polled(watch.args.slug):
            watch.take(name, data)


def unnamed() -> watch_ledger.Watch:
    """A watch of every operator event of a ledger, from its revision at the start."""
    args = types.SimpleNamespace(slug="far", name=None, all=False, since_rev=None)
    return watch_ledger.Watch(args, "ledger far", None)


@pytest.mark.feature("ledger-watch-reads-named-parts")
def test_a_remote_poll_reads_only_named_parts_and_only_after_the_ledger_changed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    generations = iter([4, 4, 5, 5])
    reads: list[set[str]] = []

    def read(slug: str, *keys: str) -> dict[str, Any]:
        reads.append(set(keys))
        return {"_meta": {"rev": len(reads)}}

    repository = types.SimpleNamespace(generation=lambda slug: next(generations), read=read)
    monkeypatch.setattr(storage, "default", lambda: repository)

    watch = unnamed()
    polls(4, watch)

    assert reads == [PARTS, PARTS]
    assert watch.since == 2


@pytest.mark.feature("ledger-watch-reads-named-parts")
def test_parts_the_watch_failed_to_show_are_read_again(monkeypatch: pytest.MonkeyPatch) -> None:
    reads: list[str] = []

    def read(slug: str, *keys: str) -> dict[str, Any]:
        reads.append(slug)
        return {"_meta": {"rev": 1}}

    def fail(state: dict[str, Any]) -> None:
        raise OSError("not shown")

    monkeypatch.setattr(storage, "default", lambda: types.SimpleNamespace(generation=lambda slug: 4, read=read))
    watch = unnamed()
    with monkeypatch.context() as broken:
        broken.setattr(watch, "show", fail)
        with pytest.raises(OSError, match="not shown"):
            polls(1, watch)

    polls(2, watch)

    assert reads == ["far", "far"]


def task(slug: str, item: str, claimant: str) -> None:
    """A task of the ledger claimed by claimant, who joined to its crew beside a master."""
    ops = [
        {"op": "join", "id": f"j-{item}-1", "by": MASTER, "role": "orchestrator"},
        {"op": "join", "id": f"j-{item}-2", "by": claimant},
        {
            "op": "task_add",
            "id": f"a-{item}",
            "by": MASTER,
            "task": item,
            "title": "Do it",
            "lane": "eng",
            "description": "word " * 40 + "\nProof: the stored outcome passes.",
        },
        {
            "op": "task_update",
            "id": f"u-{item}",
            "by": MASTER,
            "item": f"tasks/{item}",
            "fields": {"claimed_by": claimant},
        },
    ]
    _, rejected = storage.default().apply_ops(slug, ops=ops)
    assert rejected == []


@pytest.mark.feature("ledger-watch-reads-named-parts")
def test_a_comment_on_a_claimed_task_reaches_its_claimant_with_no_other_task_read(
    hive: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.tick.adapters import database_ledger

    slug, repository = hive["slug"], storage.default()
    task(slug, "t1", NAME)
    task(slug, "t2", OTHER)
    read = repository.read
    keys: list[str] = []

    def recorded(slug: str, *asked: str) -> dict[str, Any]:
        keys.extend(asked)
        return read(slug, *asked)

    def exported(*_: object) -> None:
        raise AssertionError("the watch asked for the whole ledger")

    def between() -> None:
        ops = [
            {"op": "add", "id": "c-mine", "by": "operator", "thread": "tasks/t1/comments", "text": "mine"},
            {"op": "add", "id": "c-other", "by": "operator", "thread": "phases/p1/comments", "text": "not mine"},
        ]
        _, rejected = repository.apply_ops(slug, ops=ops)
        assert rejected == []

    monkeypatch.setattr(repository, "read", recorded)
    monkeypatch.setattr(database_ledger, "client", exported)
    out, _ = watched(monkeypatch, capsys, slug, between, "--as", NAME)

    assert (out.count("[c-mine]"), out.count("[c-other]")) == (1, 0), out
    assert [key for key in keys if key.startswith("tasks")] == ["tasks/t1"]


@pytest.mark.feature("ledger-watch-reads-named-parts")
def test_a_watch_of_a_deleted_ledger_prints_why_and_exits_non_zero(
    hive: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slug = hive["slug"]
    pauses: list[float] = []

    def purge(seconds: float) -> None:
        pauses.append(seconds)
        if len(pauses) > 1:
            raise Stopped
        with storage.default().transaction() as stored:
            stored.purge(slug)

    monkeypatch.setattr(watch_ledger, "time", types.SimpleNamespace(sleep=purge))
    monkeypatch.setattr(sys, "argv", ["watch_ledger.py", slug, "--as", NAME])

    with pytest.raises(SystemExit) as stopped:
        watch_ledger.main()

    assert stopped.value.code == 1
    assert capsys.readouterr().out.splitlines()[-1] == f"STOPPED ledger watch: no ledger {slug}"
