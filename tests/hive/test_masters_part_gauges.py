"""The live gauges of a masters member carry the hive it is part of, and their reader adds it to that hive."""

from typing import Any, cast
from unittest.mock import patch

import pytest

from hooks.observability import otel, presence
from scripts.hive import auth, daemon, fold, otel_presence, registry
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

NAME, CODE = "hive-ab23", "hive-cd45"
NOW = 1_800_000_000.0


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return cast(Any, StoreDouble())


def sent(monkeypatch: pytest.MonkeyPatch, hive_id: str) -> list[tuple[str, dict[str, str]]]:
    """The gauges one beat of the hive daemon sends for the hive."""
    calls: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(registry, "show", lambda client, hive: {"name": CODE, "ui": "no"})
    monkeypatch.setattr(daemon.account_sessions, "local_processes", lambda: {"claude": {1: "a"}})
    monkeypatch.setattr(daemon.updater, "installed_version", lambda: "7.7.7")
    monkeypatch.setattr(presence, "export_agents", lambda now: None)
    monkeypatch.setattr("hooks.observability.token_monitor.export_tokens", lambda now: None)
    monkeypatch.setattr(otel, "record_gauge", lambda name, value, attrs: calls.append((name, attrs)))
    daemon.emit_presence(cast(Any, object()), hive_id, 12_500)
    return calls


def exposed(hive_id: str, name: str, agents: int, part_of: str = "", at: float = NOW) -> str:
    labels = f'hive_id="{hive_id}",hive_name="{name}",hive_release="9.0"'
    if part_of:
        labels += f',hive_part_of="{part_of}"'
    return (
        f"agentihooks_presence_hive{{{labels}}} {at}\n"
        f'agentihooks_presence_hive_agents{{harness="claude",{labels}}} {agents}\n'
    )


@pytest.mark.feature("hive-masters-part")
def test_a_refresh_tells_a_masters_member_the_name_of_its_hive_and_a_hive_nothing_new(redis: Any) -> None:
    hive, part = auth.mint(redis, NAME), auth.mint(redis, CODE)
    auth.link(redis, {part["id"]: hive["id"]})

    whole = auth.refresh(redis, hive["ledger_credential"])
    member = auth.refresh(redis, part["ledger_credential"])

    assert whole == {"id": hive["id"], "name": NAME}
    assert member == {"id": part["id"], "name": CODE, "part_of": NAME}
    assert f"{auth.PART_OF_ENV}={NAME}\n" in auth.env_text("https://hive.example", {**part, **member})
    assert auth.PART_OF_ENV not in auth.env_text("https://hive.example", {**hive, **whole})


@pytest.mark.feature("hive-masters-part")
def test_the_gauges_of_a_masters_member_carry_the_name_of_its_hive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "part")
    monkeypatch.setenv(auth.PART_OF_ENV, NAME)

    [(gauge, attrs), (agents, counted)] = sent(monkeypatch, "part")

    assert (gauge, agents) == (presence.HIVE, presence.HIVE_AGENTS)
    assert (attrs["hive.id"], attrs["hive.name"], attrs["hive.part_of"]) == ("part", NAME, NAME)
    assert counted == {**attrs, "harness": "claude"}


@pytest.mark.feature("hive-masters-part")
def test_the_gauges_of_a_hive_that_is_no_masters_member_stay_as_they_were(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "part")
    monkeypatch.setenv(auth.PART_OF_ENV, NAME)

    [(_, attrs), _] = sent(monkeypatch, "another")

    assert (attrs["hive.name"], "hive.part_of" in attrs) == (CODE, False)


@pytest.mark.feature("hive-masters-part")
def test_the_gauge_reader_shows_one_hive_with_the_agents_of_both() -> None:
    text = exposed("part", NAME, 2, part_of=NAME) + exposed("main", NAME, 3)

    [shown] = otel_presence.hives(text, NOW)

    assert (shown["id"], shown["name"], shown["agents"]) == ("main", NAME, {"claude": 5})


@pytest.mark.feature("hive-masters-part")
def test_the_gauge_reader_shows_a_masters_member_alone_under_its_hive_while_the_hive_is_silent() -> None:
    silent = NOW - otel_presence.FRESH_S - 1
    text = exposed("main", NAME, 3, at=silent) + exposed("part", NAME, 2, part_of=NAME)

    [shown] = otel_presence.hives(text, NOW)

    assert (shown["id"], shown["name"], shown["agents"]) == ("part", NAME, {"claude": 2})


@pytest.mark.feature("hive-masters-part")
def test_the_agents_of_a_silent_masters_member_no_longer_count() -> None:
    silent = NOW - otel_presence.FRESH_S - 1
    text = exposed("main", NAME, 3) + exposed("part", NAME, 2, part_of=NAME, at=silent)

    [shown] = otel_presence.hives(text, NOW)

    assert shown["agents"] == {"claude": 3}


@pytest.mark.feature("hive-masters-part")
def test_the_registered_check_passes_and_fails_once_nothing_is_folded() -> None:
    from scripts.feature_checks import masters_member_inside_hive

    assert fresh_proof.CHECKS["masters-member-inside-hive"] is masters_member_inside_hive.folded
    assert masters_member_inside_hive.folded() is True
    with patch.object(fold, "owners", return_value={}):
        assert masters_member_inside_hive.folded() is False
    with patch.object(otel_presence, "hives", return_value=[]):
        assert masters_member_inside_hive.folded() is False
