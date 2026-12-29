"""The proof a close needs from GitHub is gathered by a request of its own before the closing write, so a slow proof
costs neither that write its answer nor another write its second. The close goes through the live writer socket."""

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm import store as swarm_store
from scripts.swarm_ledger import storage, warm_writer
from scripts.tick.adapters import database_ledger, writer_client
from tests.swarm.test_close_reads_github_unlocked import COMMIT, NAMELESS
from tests.swarm.test_fresh_proof import redis
from tests.swarm.test_tests_only_proof import proof
from tests.swarm_ledger.test_warm_writer import TASK, Twins, commented, paced, twins, writer

_fixture = proof, twins, writer, paced
WRITE_S = 1.0
SLOW_S = 2.0
UNPROVEN = "needs a green dev run that executed tests/swarm/test_example.py"


@dataclass
class Host:
    """A host whose writer serves one ledger with a fix that landed tests only, and the GitHub reads it makes."""

    slug: str
    where: Path
    asked: dict[str, int] = field(default_factory=dict)
    begun: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)

    def write(self, op: dict[str, Any], timeout: float = 10.0) -> dict[str, Any]:
        sent = {"id": uuid.uuid4().hex, "by": "swarm", **op}
        with database_ledger.acting(""):
            reply: dict[str, Any] = writer_client.client("", timeout).mutate(self.slug, [sent])
        return reply

    def update(self, timeout: float = 10.0, **fields: str) -> dict[str, Any]:
        return self.write({"op": "task_update", "item": "tasks/t1", "fields": fields}, timeout)

    def close(self) -> dict[str, Any]:
        return self.update(WRITE_S, state="done", pr_url=COMMIT)

    def task(self) -> dict[str, Any]:
        found: dict[str, Any] = writer_client.client("", 10.0).request(self.slug, "tasks/t1")["data"]
        return found


@pytest.fixture
def host(
    twins: Twins,  # noqa: F811
    writer: Path,  # noqa: F811
    proof: dict[str, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[Host]:
    store = redis()
    monkeypatch.setattr(swarm_store, "connect", lambda environ=None: swarm_store.RedisStore(store))
    monkeypatch.setattr(writer_client, "socket_path", lambda: writer)
    monkeypatch.setattr(fresh_proof, "GATHERED", {}, raising=False)
    found = Host(twins.here, writer)
    found.release.set()
    serving = threading.local()
    read, replied = fresh_proof._read, warm_writer.replied

    def noted(path: str) -> Any:
        served = getattr(serving, "path", "")
        found.asked[served] = found.asked.get(served, 0) + 1
        found.begun.set()
        found.release.wait(10.0)
        return read(path)

    def named(asked: dict[str, Any]) -> tuple[int, bytes]:
        serving.path = asked["path"]
        return replied(asked)

    monkeypatch.setattr(fresh_proof, "_read", noted)
    monkeypatch.setattr(warm_writer, "replied", named)
    found.write({key: value for key, value in TASK.items() if key not in ("id", "by")})
    document = storage.default().export_document(found.slug)
    document["tasks"][0].update(change="fix", repairs="a test that reads the clock on the wall")
    storage.default().import_document(found.slug, document, replace=True)
    assert found.task()["change"] == "fix"
    yield found
    found.release.set()


def started(work: Callable[[], object]) -> tuple[threading.Thread, list[object]]:
    """The thread that runs ``work`` and the list its answer or its error goes to."""
    ended: list[object] = []

    def run() -> None:
        try:
            ended.append(work())
        except Exception as exc:
            ended.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, ended


@pytest.mark.feature("close-proof-gathered-first")
@pytest.mark.wall_clock
def test_a_small_write_beside_a_slow_proof_is_quick_and_the_close_is_answered(host: Host) -> None:
    host.release.clear()
    thread, ended = started(host.close)
    assert host.begun.wait(10.0)
    before = time.monotonic()
    assert commented(host.where, host.slug) == 200
    assert time.monotonic() - before < 1.0
    time.sleep(SLOW_S)
    host.release.set()
    thread.join(10.0)
    assert [reply["rejected"] for reply in ended if isinstance(reply, dict)] == [[]], ended
    assert host.task()["state"] == "done"


@pytest.mark.feature("close-proof-gathered-first")
def test_the_closing_write_asks_github_nothing(host: Host) -> None:
    assert host.close()["rejected"] == []
    assert set(host.asked) == {writer_client.LANDINGS}


@pytest.mark.feature("close-proof-gathered-first")
def test_a_refusal_names_its_reason_and_the_next_try_asks_afresh(
    host: Host,
    proof: dict[str, Any],  # noqa: F811
) -> None:
    proof["run"]["conclusion"] = "failure"
    refused = host.close()
    assert len(refused["rejected"]) == 1
    assert any(UNPROVEN in text for text in refused["_meta"]["warnings"])
    assert host.task()["state"] != "done"
    proof["run"]["conclusion"] = "success"
    assert host.close()["rejected"] == []
    assert set(host.asked) == {writer_client.LANDINGS}


@pytest.mark.feature("close-proof-gathered-first")
def test_a_product_landing_is_still_refused_without_its_check(
    host: Host,
    proof: dict[str, Any],  # noqa: F811
) -> None:
    proof["files"].append({"filename": "scripts/product.py"})
    refused = host.close()
    assert len(refused["rejected"]) == 1
    assert any(NAMELESS in text for text in refused["_meta"]["warnings"])


@pytest.mark.feature("close-proof-gathered-first")
def test_a_proof_that_never_ends_writes_nothing_and_says_so(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(writer_client, "LANDINGS_S", 0.3)
    host.release.clear()
    with pytest.raises(TimeoutError, match="nothing was written"):
        host.close()
    host.release.set()
    assert host.task()["state"] != "done"


@pytest.mark.feature("close-proof-gathered-first")
def test_a_writer_that_knows_no_landings_request_closes_as_before(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(writer_client, "LANDINGS", "unknown")
    assert host.close()["rejected"] == []
    assert set(host.asked) == {"operations"}


@pytest.mark.feature("close-proof-gathered-first")
def test_a_kept_answer_serves_its_own_ledger_and_landing_until_it_is_old(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = {"id": "t1", "change": "fix", "pr_url": COMMIT}
    fresh_proof.gather_landings(host.slug, [task])
    asked = host.asked[""]
    assert list(fresh_proof.ask_landings(host.slug, [task]).values()) == [""]
    assert host.asked[""] == asked
    fresh_proof.ask_landings("another", [task])
    assert host.asked[""] == 2 * asked
    fresh_proof.ask_landings(host.slug, [{**task, "issue_url": "https://github.com/other/r/issues/1"}])
    assert host.asked[""] > 2 * asked
    asked = host.asked[""]
    monkeypatch.setattr(fresh_proof, "GATHERED_S", 0)
    fresh_proof.ask_landings(host.slug, [task])
    assert host.asked[""] > asked


@pytest.mark.feature("close-proof-gathered-first")
@pytest.mark.parametrize(
    "fields", [{"issue_url": "https://github.com/o/r/issues/2"}, {"state": "claimed", "claimed_by": "eng@ab-1"}]
)
def test_a_write_that_closes_nothing_sends_one_request(
    host: Host, fields: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[str] = []
    ask = writer_client.ask

    def noted(sock: Any, slug: str, path: str, payload: dict[str, Any] | None) -> tuple[int, bytes]:
        sent.append(path)
        return ask(sock, slug, path, payload)

    monkeypatch.setattr(writer_client, "ask", noted)
    host.update(10.0, **fields)
    assert sent == ["tasks/t1", "operations"]


@pytest.mark.feature("close-proof-gathered-first")
@pytest.mark.parametrize("item", [None, "t1", "phases/p1"])
def test_a_close_that_names_no_task_is_left_to_the_write(item: str | None) -> None:
    named = {"op": "task_update", "item": "tasks/t1", "fields": {"state": "done"}}
    assert writer_client.closing({"ops": [{**named, "item": item}, {"op": "add"}, named]}) == [named]
