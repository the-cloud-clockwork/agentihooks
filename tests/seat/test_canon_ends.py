"""A canon note ends seven days after it is written or renewed; the operator's words keep it longer."""

import json
from typing import Any

import pytest

import scripts.seat_brief as seat_brief
from scripts import ttl
from scripts.inbox import seats
from scripts.inbox.seats import SeatError
from scripts.seat_brief import sources
from scripts.swarm import cli
from scripts.swarm_ledger import ledger_relay
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run  # noqa: F401

SHIPPED = 1_798_070_400_000
DAY = ttl.DAY_MS
MASTER, ENGINEER = "master@a1b2c3-0001", "engineer@a1b2c3-0001"
SEAT = "master@sw"
WORDS = "keep the runner rule for the whole month"


@pytest.fixture(autouse=True)
def real_end_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ttl, "STANDING_SHIPPED_AT_MS", SHIPPED)


def _at(monkeypatch: pytest.MonkeyPatch, days: int) -> int:
    now = SHIPPED + days * DAY
    monkeypatch.setattr(seats, "_now_ms", lambda: now)
    monkeypatch.setattr(sources.note_age, "now_ms", lambda: now)
    monkeypatch.setattr(cli, "now_ms", lambda: now)
    return now


def _swarm(seated: tuple[Any, Any, Any]) -> Any:
    swarm, ledger, _ = seated
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    return swarm


@pytest.mark.feature("standing-instructions-end")
def test_an_ended_canon_note_reaches_no_agent_and_a_forced_one_stays(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = _swarm(env)
    monkeypatch.setattr(sources, "connect", lambda: swarm)
    memory = swarm.memory
    written = _at(monkeypatch, 1)
    memory.learn(SEAT, MASTER, "old order", 1, "canon", warrant="he typed the old order")
    memory.learn(SEAT, MASTER, "forced order", 1, "canon", warrant="he typed the forced order")
    memory.renew(SEAT, 2, MASTER, "he forced it", written, ttl_ms=30 * DAY, forced=WORDS)
    seated = {"AGENTIHOOKS_SWARM": "sw", "AGENTIHOOKS_AGENT_NAME": ENGINEER}
    seat_brief.main(["brief"], seated)
    assert "old order" in capsys.readouterr().out

    ended = _at(monkeypatch, 7)

    seat_brief.main(["brief"], seated)
    brief = capsys.readouterr().out
    assert "old order" not in brief
    assert "forced order" in brief
    assert [note["text"] for note in memory.scoped("sw", "eng-1@sw")] == ["forced order"]
    assert memory.learned(SEAT)[0]["retired"]["by"] == "ttl"
    assert memory.expire("sw", ended) == {SEAT: 1}
    stored = [json.loads(raw) for raw in swarm.redis.lrange(memory.key(SEAT, "learned"), 0, -1)]
    assert [note.get("retired", {}).get("by") for note in stored] == ["ttl", None]


@pytest.mark.feature("standing-instructions-end")
def test_a_renewed_canon_note_ends_seven_days_after_its_renewal(
    env: tuple[Any, Any, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _swarm(env).memory
    _at(monkeypatch, 0)
    memory.learn(SEAT, MASTER, "standing order", SHIPPED, "canon", warrant="he typed the order")
    ended = _at(monkeypatch, 9)
    memory.expire("sw", ended)
    assert memory.scoped("sw", SEAT) == []

    memory.renew(SEAT, 1, MASTER, "it still holds", ended)

    assert [note["text"] for note in memory.scoped("sw", SEAT)] == ["standing order"]
    _at(monkeypatch, 15)
    assert len(memory.scoped("sw", SEAT)) == 1
    _at(monkeypatch, 16)
    assert memory.scoped("sw", SEAT) == []


@pytest.mark.feature("standing-instructions-end")
def test_a_renewal_above_seven_days_needs_his_recorded_words(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = _swarm(env)
    memory = swarm.memory
    now = _at(monkeypatch, 1)
    memory.learn(SEAT, MASTER, "standing order", SHIPPED, "canon", warrant="he typed the order")
    monkeypatch.setattr(ledger_relay, "verified", lambda by, quote: WORDS if quote in WORDS else "")
    renew = ("sw", "--as", MASTER, "renew", "master", "1", "--reason", "it holds")

    with pytest.raises(SeatError, match="seven days"):
        memory.renew(SEAT, 1, MASTER, "it holds", now, ttl_ms=8 * DAY)
    assert run(*renew, "--ttl", "30d") != 0
    assert run(*renew, "--ttl", "30d", "--quote", "he never said this at all") != 0
    assert run("sw", "--as", ENGINEER, "renew", "master", "1", "--reason", "it holds") != 0
    assert "renewals" not in memory.learned(SEAT)[0]
    capsys.readouterr()

    assert run(*renew, "--ttl", "30d", "--quote", "for the whole month") == 0

    note = memory.learned(SEAT)[0]
    assert (note["ends_at"], note["forced"]) == (now + 30 * DAY, WORDS)
    assert json.loads(capsys.readouterr().out)["ends"] == ttl.iso(now + 30 * DAY)


@pytest.mark.feature("standing-instructions-end")
def test_a_restored_canon_note_keeps_the_end_he_forced(
    env: tuple[Any, Any, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    memory = _swarm(env).memory
    now = _at(monkeypatch, 1)
    for text in ("forced order", "plain order"):
        memory.learn(SEAT, MASTER, text, SHIPPED, "canon", warrant="he typed the order")
    memory.renew(SEAT, 1, MASTER, "he forced it", now, ttl_ms=30 * DAY, forced=WORDS)
    for number in (1, 2):
        memory.retire(SEAT, number, MASTER, "by mistake", now)
        memory.restore(SEAT, number, MASTER, "it holds", now, memory.learned(SEAT)[number - 1]["retired"])

    forced, plain = memory.learned(SEAT)

    assert (ttl.standing_end(forced), forced["forced"]) == (now + 30 * DAY, WORDS)
    assert ttl.standing_end(plain) == now + 7 * DAY
