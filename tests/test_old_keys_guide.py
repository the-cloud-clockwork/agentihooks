"""The way back of an install that runs on an empty store, as the Kubernetes guide gives it.

The move command left the tree and lives only in the image of release 2.17.1581, so the guide quotes its refusal, and its
script runs here on a stand in for that command's module.
"""

import re
import sys
import textwrap
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

pytestmark = pytest.mark.unit

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "getting-started" / "kubernetes-quick-start.md"
TITLE = "Bring old keys into a store that is already in use"
REFUSAL = "the keys are not on redis, where a move to records starts"
OPEN, HELD = b"records", b"held records bring-old-keys"


@dataclass(frozen=True)
class Kept:
    kind: str
    value: Any
    ends: int = 0

    def mark(self) -> tuple[str, int]:
        return repr((self.kind, self.value)), self.ends


Keys = dict[str, Kept]


class MoveError(RuntimeError):
    pass


@dataclass
class Store:
    """The records of the new store: its gate, the rights a finished move leaves, and its keys."""

    keys: Keys
    notes: dict[str, bytes] = field(default_factory=lambda: {"_gate": OPEN})
    gates: list[bytes] = field(default_factory=list[bytes])
    loses: str = ""

    def get(self, name: str) -> SimpleNamespace:
        return SimpleNamespace(value=self.notes.get(name))


def _module(store: Store, old: Keys) -> ModuleType:
    class Side:
        def __init__(self, _redis: object, _records: Store, name: str) -> None:
            self.redis = old if name == "redis" else store.keys

        def keys(self) -> set[str]:
            return set(self.redis)

        def now_ms(self) -> int:
            return 0

        def write(self, page: Mapping[str, Kept]) -> None:
            assert self.redis is store.keys, "the script writes the old Redis"
            store.gates.append(store.notes["_gate"])
            self.redis.update({key: kept for key, kept in page.items() if key != store.loses})

    def turn(records: Store, was: bytes, to: bytes) -> None:
        assert records.notes["_gate"] == was
        records.notes["_gate"] = to

    def differ(one: dict[str, object], later: dict[str, object], _now: int) -> list[str]:
        return [key for key in one if one[key] != later.get(key)]

    def read_page(redis: Keys, keys: Iterable[str]) -> Keys:
        return {key: redis[key] for key in keys if key in redis}

    module = ModuleType("scripts.inbox.records_move")
    vars(module).update(
        MoveError=MoveError, PAGE=2, SETTLE_S=0, Side=Side, read_page=read_page, open_records=lambda: store,
        _turn=turn, _differ=differ, _stop_writes=lambda _redis, records, _gate: records.notes.update(_rights=b"{}"),
    )  # fmt: skip
    return module


def _section() -> str:
    found = re.search(rf"^### {re.escape(TITLE)}\n(.*?)(?=^##)", GUIDE.read_text(), re.M | re.S)
    assert found, f"the guide has no part named {TITLE}"
    return found[1]


def _bring(monkeypatch: pytest.MonkeyPatch, store: Store, old: Keys, *flags: str) -> None:
    found = re.search(r"<<'SCRIPT'\n(.*?)^ *SCRIPT$", _section(), re.M | re.S)
    assert found, "the guide holds no script"
    module = _module(store, old)
    monkeypatch.setitem(sys.modules, "scripts.inbox.records_move", module)
    monkeypatch.setattr("scripts.inbox.records_move", module, raising=False)
    monkeypatch.setattr("scripts.swarm.store.redis_client", lambda: None, raising=False)
    monkeypatch.setattr(sys, "argv", ["-", *flags])
    exec(compile(textwrap.dedent(found[1]), "bring-old-keys.py", "exec"), {"__name__": "__main__"})


@pytest.mark.feature("old-keys-join-an-open-store")
def test_the_guide_names_the_refusal_of_the_move_command_and_how_to_see_the_state() -> None:
    part, page = _section(), GUIDE.read_text()
    assert f"```text\n{REFUSAL}\n```" in part
    assert 'open_records().get("_rights").value' in part
    assert "get pvc data-agentihooks-swarm-redis-0" in part
    link = "#" + TITLE.lower().replace(" ", "-")
    rows = [line for line in page.splitlines() if line.startswith("|") and REFUSAL in line]
    assert rows and all(link in row for row in rows)


@pytest.mark.feature("old-keys-join-an-open-store")
def test_old_keys_are_added_and_nothing_written_since_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    old = {
        "a:index": Kept("set", ["old", "shared"]),
        "a:hives": Kept("hash", {"one": "old", "two": "old"}),
        "a:order": Kept("zset", {"one": 1.0, "two": 2.0}),
        "a:state:fencing:revision": Kept("string", "40"),
        "a:state:names:revision": Kept("string", "3"),
        "a:mode": Kept("string", "old"),
        "a:log": Kept("list", ["old"]),
        "a:kind": Kept("list", ["old"]),
        "a:only-old": Kept("string", "old", ends=99),
    }
    since = {
        "a:index": Kept("set", ["new", "shared"]),
        "a:hives": Kept("hash", {"one": "new"}),
        "a:order": Kept("zset", {"one": 5.0}, ends=7),
        "a:state:fencing:revision": Kept("string", "9"),
        "a:state:names:revision": Kept("string", "12"),
        "a:mode": Kept("string", "new"),
        "a:log": Kept("list", ["new"]),
        "a:kind": Kept("set", ["new"]),
        "a:only-new": Kept("string", "new"),
    }
    store, before = Store(dict(since)), dict(old)

    _bring(monkeypatch, store, old, "--apply")

    assert store.keys == since | {
        "a:index": Kept("set", ["new", "old", "shared"]),
        "a:hives": Kept("hash", {"one": "new", "two": "old"}),
        "a:order": Kept("zset", {"one": 5.0, "two": 2.0}, ends=7),
        "a:state:fencing:revision": Kept("string", "40"),
        "a:only-old": Kept("string", "old", ends=99),
    }
    assert old == before
    assert store.gates and set(store.gates) == {HELD}, "a key was written while the store was open"
    assert store.notes == {"_gate": OPEN, "_rights": b"{}"}


@pytest.mark.feature("old-keys-join-an-open-store")
def test_the_names_of_the_keys_that_stay_as_they_were_are_printed(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = Store({"a:mode": Kept("string", "new"), "a:same": Kept("string", "same")})
    _bring(monkeypatch, store, {"a:mode": Kept("string", "old"), "a:same": Kept("string", "same")}, "--apply")
    assert '"kept as they were since": ["a:mode"]' in capsys.readouterr().out


@pytest.mark.feature("old-keys-join-an-open-store")
def test_a_count_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store({})
    _bring(monkeypatch, store, {"a:only-old": Kept("string", "old")})
    assert (store.keys, store.notes) == ({}, {"_gate": OPEN})


@pytest.mark.feature("old-keys-join-an-open-store")
@pytest.mark.parametrize("notes", [{"_gate": OPEN, "_rights": b"{}"}, {"_gate": b"held redis other"}, {}])
def test_a_store_that_was_moved_or_is_not_open_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, notes: dict[str, bytes]
) -> None:
    store = Store({}, dict(notes))
    with pytest.raises(SystemExit, match="nothing to bring over"):
        _bring(monkeypatch, store, {"a:deleted-since": Kept("string", "old")}, "--apply")
    assert (store.keys, store.notes) == ({}, notes)


@pytest.mark.feature("old-keys-join-an-open-store")
def test_a_key_that_reads_back_wrong_opens_the_store_again_and_the_next_run_ends_the_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, old = Store({}, loses="a:two"), {"a:one": Kept("string", "1"), "a:two": Kept("string", "2")}
    with pytest.raises(MoveError, match="1 keys of the store differ"):
        _bring(monkeypatch, store, old, "--apply")
    assert store.notes == {"_gate": OPEN}
    store.loses = ""
    _bring(monkeypatch, store, old, "--apply")
    assert store.keys == old


@pytest.mark.feature("old-keys-join-an-open-store")
def test_a_run_that_was_killed_is_taken_up_by_the_next_one(monkeypatch: pytest.MonkeyPatch) -> None:
    store, old = Store({}, {"_gate": HELD}), {"a:one": Kept("string", "1")}
    _bring(monkeypatch, store, old, "--apply")
    assert (store.keys, store.notes["_gate"]) == (old, OPEN)
