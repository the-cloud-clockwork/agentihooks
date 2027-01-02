"""Culture lines never end; culture remove drops one line and unindexes it."""

from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import seats
from scripts.inbox.seats import SwarmCulture
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.instruction_register.swarm_sources import culture_entries
from scripts.swarm import cli
from scripts.swarm.cli_parser import build_parser

NOW = 1_798_156_800_000
TEXT = "# Culture\n\n- keep shipping\n- review twice\n"


@pytest.fixture
def culture(monkeypatch: pytest.MonkeyPatch) -> SwarmCulture:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(seats, "_now_ms", lambda: NOW)
    return SwarmCulture(StoreDouble())


def _index(culture: SwarmCulture, line: str) -> None:
    ref = culture_entries(line)[0].ref
    culture.redis.hset(f"{RedisVectorStore(culture.redis)._key('swarm:probe:culture')}", ref, "{}")


def _indexed(culture: SwarmCulture, line: str) -> bool:
    key = RedisVectorStore(culture.redis)._key("swarm:probe:culture")
    return bool(culture.redis.hexists(key, culture_entries(line)[0].ref))


@pytest.mark.feature("standing-entries-never-end")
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


@pytest.mark.feature("standing-entries-never-end")
def test_culture_remove_refuses_a_heading_line(culture: SwarmCulture) -> None:
    from scripts.inbox.seats import SeatError

    culture.set("probe", TEXT)
    with pytest.raises(SeatError, match="no instruction line 1"):
        culture.remove("probe", 1)
    assert culture.get("probe") == TEXT


@pytest.mark.feature("standing-entries-never-end")
def test_a_write_dates_only_the_line_it_adds_or_changes(culture: SwarmCulture) -> None:
    culture.redis.set(culture.key("probe"), TEXT)
    culture.add("probe", "label hypotheses")
    assert sorted(culture.redis.hgetall(culture.dates_key("probe"))) == ["- label hypotheses"]
    culture.set("probe", TEXT.replace("review twice", "review once") + "- label hypotheses\n")
    assert sorted(culture.redis.hgetall(culture.dates_key("probe"))) == ["- label hypotheses", "- review once"]
