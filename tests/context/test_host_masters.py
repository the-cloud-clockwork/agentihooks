"""The newest answered look up of the live masters a host keeps for its sessions."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks import config, state_file
from hooks.context import host_masters
from scripts.events.config import BACKEND_ENV, SWARMS_ENV, URL_ENV

pytestmark = pytest.mark.unit
NOW = 1_800_000_000.0
STORE = {BACKEND_ENV: "nats", URL_ENV: "tls://one:4222"}


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path)
    return tmp_path


def note(account: str, at: float) -> None:
    host_masters.note("claude", {account}, at, STORE)


def newest(now: float) -> frozenset[str] | None:
    return host_masters.newest("claude", now, 120.0, STORE)


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
@pytest.mark.parametrize(("age", "used"), [(0.0, True), (119.9, True), (120.0, False), (121.0, False), (-0.1, False)])
def test_an_answer_counts_under_two_minutes_and_never_from_the_future(age: float, used: bool) -> None:
    note("main", NOW)
    assert newest(NOW + age) == (frozenset({"main"}) if used else None)


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
@pytest.mark.parametrize("newer_by", [3, 300])
def test_the_newest_answer_counts_also_when_an_older_one_is_written_after_it(
    monkeypatch: pytest.MonkeyPatch, newer_by: int
) -> None:
    monkeypatch.setattr(host_masters, "time", Mock(time=lambda: NOW + newer_by))
    note("old", NOW - 1)
    note("new", NOW + newer_by)
    note("late", NOW)
    assert newest(NOW + newer_by) == frozenset({"new"})


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
@pytest.mark.parametrize("ahead", [60, 3_600])
def test_an_answer_from_the_future_gives_way_to_the_next_one(monkeypatch: pytest.MonkeyPatch, ahead: int) -> None:
    monkeypatch.setattr(host_masters, "time", Mock(time=lambda: NOW))
    note("ahead", NOW + ahead)
    assert newest(NOW) is None
    note("main", NOW)
    assert newest(NOW) == frozenset({"main"})


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
@pytest.mark.parametrize(
    ("harness", "environ"),
    [
        ("codex", STORE),
        ("claude", {**STORE, URL_ENV: "tls://two:4222"}),
        ("claude", {**STORE, SWARMS_ENV: "other"}),
    ],
)
def test_an_answer_counts_only_for_its_harness_store_and_swarms(harness: str, environ: dict[str, str]) -> None:
    note("main", NOW)
    assert host_masters.newest(harness, NOW, 120.0, environ) is None


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
@pytest.mark.parametrize(
    "text",
    [
        "",
        "{",
        "[]",
        '{"accounts": ["main"]}',
        '{"at": "now", "accounts": ["main"]}',
        '{"at": NaN, "accounts": ["main"]}',
        '{"at": 1800000000.0}',
        '{"at": 1800000000.0, "accounts": "main"}',
        '{"at": 1800000000.0, "accounts": [1]}',
    ],
)
def test_a_record_that_cannot_be_read_counts_as_no_answer(home: Path, text: str) -> None:
    note("main", NOW)
    (record,) = (home / state_file.FOLDER / host_masters.KIND).glob("*.json")
    record.write_text(text)
    assert newest(NOW) is None
    note("main", NOW)
    assert newest(NOW) == frozenset({"main"})


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
def test_a_process_without_a_swarm_store_shares_nothing(home: Path) -> None:
    environ = {"REDIS_URL": "redis://old"}
    host_masters.note("claude", {"main"}, NOW, environ)
    assert host_masters.newest("claude", NOW, 120.0, environ) is None
    assert not (home / state_file.FOLDER).exists()


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
def test_an_answer_without_a_masters_account_is_an_answer() -> None:
    host_masters.note("claude", (), NOW, STORE)
    assert newest(NOW) == frozenset()
