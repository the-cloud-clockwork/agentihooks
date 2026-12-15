"""Each culture line ends seven days after it is written; culture remove drops one line; ended lines leave the index."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import ttl
from scripts.inbox import seats
from scripts.inbox.seats import SwarmCulture
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm_sources import culture_entries
from scripts.swarm import cli
from scripts.swarm.cli_parser import build_parser

NOW = ttl.SHIPPED_AT_MS + ttl.DAY_MS
TEXT = "# Culture\n\n- keep shipping\n- review twice\n"


@pytest.fixture
def culture(monkeypatch: pytest.MonkeyPatch) -> SwarmCulture:
    from fakeredis import FakeRedis

    monkeypatch.setattr(seats, "_now_ms", lambda: NOW)
    return SwarmCulture(FakeRedis(decode_responses=True))


def _index(culture: SwarmCulture, line: str) -> None:
    ref = culture_entries(line)[0].ref
    culture.redis.hset(f"{RedisVectorStore(culture.redis)._key('swarm:probe:culture')}", ref, "{}")


def _indexed(culture: SwarmCulture, line: str) -> bool:
    key = RedisVectorStore(culture.redis)._key("swarm:probe:culture")
    return bool(culture.redis.hexists(key, culture_entries(line)[0].ref))


@pytest.mark.feature("instruction-ttl-culture")
def test_each_written_line_carries_an_end_seven_days_out(culture: SwarmCulture) -> None:
    culture.set("probe", TEXT)
    culture.add("probe", "label hypotheses")
    dates = culture.redis.hgetall(culture.dates_key("probe"))
    assert sorted(dates) == ["- keep shipping", "- label hypotheses", "- review twice"]
    assert {json.loads(raw)["ends_at"] for raw in dates.values()} == {NOW + ttl.DEFAULT_TTL_MS}
    assert culture.get("probe") == TEXT + "- label hypotheses\n"


@pytest.mark.feature("instruction-ttl-culture")
def test_expire_drops_ended_lines_keeps_the_text_shape_and_unindexes_them(culture: SwarmCulture) -> None:
    culture.set("probe", TEXT)
    culture.redis.hset(culture.dates_key("probe"), "- review twice", json.dumps({"at": 0, "ends_at": NOW - 1}))
    _index(culture, "- review twice")
    _index(culture, "- keep shipping")
    assert culture.expire("probe", NOW) == ["- review twice"]
    assert culture.get("probe") == "# Culture\n\n- keep shipping\n"
    assert not _indexed(culture, "- review twice")
    assert _indexed(culture, "- keep shipping")
    assert culture.expire("probe", NOW + ttl.DEFAULT_TTL_MS) == ["- keep shipping"]
    assert culture.get("probe") == "# Culture\n\n"


@pytest.mark.feature("instruction-ttl-culture")
def test_a_line_without_a_date_ends_seven_days_after_the_ship_date(culture: SwarmCulture) -> None:
    culture.redis.set(culture.key("probe"), TEXT)
    assert culture.expire("probe", ttl.SHIPPED_AT_MS + ttl.DEFAULT_TTL_MS - 1) == []
    assert culture.expire("probe", ttl.SHIPPED_AT_MS + ttl.DEFAULT_TTL_MS) == ["- keep shipping", "- review twice"]


@pytest.mark.feature("instruction-ttl-culture")
def test_culture_remove_drops_the_numbered_line(
    culture: SwarmCulture, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    culture.set("probe", TEXT)
    _index(culture, "- keep shipping")
    store: Any = SimpleNamespace(culture=culture, config=lambda slug: None)
    monkeypatch.setattr(cli, "_master_or_operator", lambda *args, **kwargs: "operator")
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", "remove", "3"]))
    assert capsys.readouterr().out == "# Culture\n\n- review twice\n"
    assert not _indexed(culture, "- keep shipping")
    assert "- keep shipping" not in culture.redis.hgetall(culture.dates_key("probe"))


@pytest.mark.feature("instruction-ttl-culture")
def test_culture_remove_refuses_a_heading_line(culture: SwarmCulture) -> None:
    from scripts.inbox.seats import SeatError

    culture.set("probe", TEXT)
    with pytest.raises(SeatError, match="no instruction line 1"):
        culture.remove("probe", 1)
    assert culture.get("probe") == TEXT


@pytest.mark.feature("instruction-ttl-culture")
def test_a_write_dates_only_the_line_it_adds_or_changes(culture: SwarmCulture) -> None:
    culture.redis.set(culture.key("probe"), TEXT)
    culture.add("probe", "label hypotheses")
    assert sorted(culture.redis.hgetall(culture.dates_key("probe"))) == ["- label hypotheses"]
    culture.set("probe", TEXT.replace("review twice", "review once") + "- label hypotheses\n")
    assert sorted(culture.redis.hgetall(culture.dates_key("probe"))) == ["- label hypotheses", "- review once"]
    assert culture.expire("probe", ttl.SHIPPED_AT_MS + ttl.DEFAULT_TTL_MS) == ["- keep shipping"]


def _write_for_a_month(culture: SwarmCulture, monkeypatch: pytest.MonkeyPatch, words: list[str], by: str) -> None:
    store: Any = SimpleNamespace(culture=culture, config=lambda slug: None)
    monkeypatch.setattr(cli, "_master_or_operator", lambda *args, **kwargs: by)
    monkeypatch.setattr(cli, "_read", lambda path, label: "- hold the line\n")
    cli.cmd_culture(store, build_parser().parse_args(["probe", "culture", *words, "--ttl", "30d"]))


@pytest.mark.feature("instruction-ttl-culture")
@pytest.mark.parametrize("words", [["add", "hold the line"], ["set", "culture.md"]])
def test_an_agent_cannot_write_a_culture_line_living_past_seven_days(
    culture: SwarmCulture, monkeypatch: pytest.MonkeyPatch, words: list[str]
) -> None:
    from scripts.swarm.store import SwarmError

    with pytest.raises(SwarmError, match=ttl.REFUSAL):
        _write_for_a_month(culture, monkeypatch, words, "master@probe-1")
    assert culture.get("probe") == ""


@pytest.mark.feature("instruction-ttl-culture")
@pytest.mark.parametrize("words", [["add", "hold the line"], ["set", "culture.md"]])
def test_the_operator_writes_a_culture_line_living_past_seven_days(
    culture: SwarmCulture, monkeypatch: pytest.MonkeyPatch, words: list[str]
) -> None:
    _write_for_a_month(culture, monkeypatch, words, "operator")
    dated = json.loads(culture.redis.hget(culture.dates_key("probe"), "- hold the line"))
    assert dated["ends_at"] == NOW + 30 * ttl.DAY_MS


@pytest.mark.feature("instruction-ttl-culture")
def test_a_set_with_a_ttl_ends_every_line_then_even_unchanged_ones(culture: SwarmCulture) -> None:
    culture.set("probe", TEXT)
    culture.set("probe", TEXT, ttl_ms=30 * ttl.DAY_MS, operator=True)
    dates = culture.redis.hgetall(culture.dates_key("probe"))
    assert sorted(dates) == ["- keep shipping", "- review twice"]
    assert {json.loads(raw)["ends_at"] for raw in dates.values()} == {NOW + 30 * ttl.DAY_MS}


@pytest.mark.feature("instruction-ttl-culture")
def test_the_ttl_words_are_refused_past_seven_days_unless_the_operator_is_named() -> None:
    from scripts.swarm import instruction_cli
    from scripts.swarm.store import SwarmError

    with pytest.raises(SwarmError, match=ttl.REFUSAL):
        instruction_cli.ttl_ms("30d")
    assert instruction_cli.ttl_ms("30d", operator=True) == 30 * ttl.DAY_MS
