import fcntl
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from hooks import config
from scripts.inbox import outbox
from scripts.inbox.store import InboxStore


@pytest.fixture
def store() -> InboxStore:
    import fakeredis

    return InboxStore(fakeredis.FakeRedis(decode_responses=True))


@pytest.fixture
def root() -> Path:
    return Path(config.AGENTIHOOKS_HOME)


@pytest.fixture
def sealed(root: Path) -> Iterator[Path]:
    (root / "inbox-outbox").mkdir()
    yield root
    root.chmod(0o755)


def line(text: str) -> str:
    args = {"address": "bob", "text": text, "ref": "", "fyi": False, "task": ""}
    return json.dumps(outbox.record("post", "alice", args)) + "\n"


def texts(store: InboxStore) -> list[str]:
    return [item.text for item in store.inbox("bob")]


@pytest.mark.feature("codex-planner-outbox")
def test_every_outbox_file_lives_in_one_folder_of_the_home(root: Path) -> None:
    outbox.append(json.loads(line("queued")))
    assert {path.name for path in root.iterdir() if path.name.startswith("inbox-outbox")} == {"inbox-outbox"}
    assert {path.parent for path in (outbox.path(), outbox.skipped_path(), outbox.attempts_path())} == {
        root / "inbox-outbox"
    }


@pytest.mark.feature("codex-planner-outbox")
def test_records_of_the_old_path_replay_first_and_once(root: Path, store: InboxStore) -> None:
    (root / outbox.NAME).write_text(line("one") + line("two"))
    (root / outbox.SKIPPED).write_text('{"reason": "old", "line": "x"}\n')
    (root / outbox.ATTEMPTS).write_text("{}")
    outbox.append(json.loads(line("three")))
    assert outbox.waiting("redis")
    assert outbox.status() == {"queued": 3, "retrying": 0, "set_aside": 1}
    report = outbox.flush(store)
    assert (len(report.applied), report.left) == (3, 0)
    assert outbox.flush(store).applied == []
    assert texts(store) == ["one", "two", "three"]
    assert not (root / outbox.NAME).exists()
    assert not (root / outbox.SKIPPED).exists()
    assert not (root / outbox.ATTEMPTS).exists()
    assert outbox.skipped_path().read_text() == '{"reason": "old", "line": "x"}\n'


@pytest.mark.feature("codex-planner-outbox")
def test_a_send_waits_behind_the_records_of_the_old_path(root: Path, store: InboxStore) -> None:
    (root / outbox.NAME).write_text(line("one"))
    assert outbox.post(store, outbox.Post("alice", "bob", "two")) is None
    assert texts(store) == []
    outbox.flush(store)
    assert texts(store) == ["one", "two"]


@pytest.mark.feature("codex-planner-outbox")
def test_a_move_cut_short_before_the_old_file_went_sends_nothing_twice(root: Path, store: InboxStore) -> None:
    old = line("one")
    outbox.append(json.loads(old))
    outbox.append(json.loads(line("two")))
    (root / outbox.NAME).write_text(old)
    outbox.flush(store)
    assert texts(store) == ["one", "two"]
    assert not (root / outbox.NAME).exists()


@pytest.mark.feature("codex-planner-outbox")
def test_nothing_replays_while_an_older_release_holds_its_lock(root: Path, store: InboxStore) -> None:
    (root / outbox.NAME).write_text(line("one"))
    outbox.append(json.loads(line("two")))
    with (root / outbox.LOCK).open("a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert outbox.flush(store).applied == []
        assert texts(store) == []
    outbox.flush(store)
    assert texts(store) == ["one", "two"]


@pytest.mark.feature("codex-planner-outbox")
def test_a_queue_another_process_removes_before_the_read_counts_as_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "exists", lambda self: True)
    assert not outbox.waiting()
    assert not outbox.waiting("redis")
    assert not outbox.holds("item")


@pytest.mark.feature("codex-planner-outbox")
def test_a_read_only_home_still_queues_and_replays_and_leaves_the_old_records(sealed: Path, store: InboxStore) -> None:
    old = line("old")
    (sealed / outbox.NAME).write_text(old)
    sealed.chmod(0o555)
    for text in ("first", "second"):
        assert outbox.submit(None, json.loads(line(text)), lambda *_: {})["state"] == "queued"
    assert len(outbox.flush(store).applied) == 2
    assert outbox.flush(store).applied == []
    assert texts(store) == ["first", "second"]
    assert not outbox.waiting("redis")
    assert (sealed / outbox.NAME).read_text() == old
    sealed.chmod(0o755)
    outbox.flush(store)
    assert texts(store) == ["first", "second", "old"]
