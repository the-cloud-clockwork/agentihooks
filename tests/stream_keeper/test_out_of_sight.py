import asyncio
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest
from nats.aio.client import Client

from scripts.stream_keeper import lead, mend, service, watch
from scripts.stream_keeper.service import Keeper
from tests.stream_keeper.test_kept_streams import HELD, lines, stream, view
from tests.stream_keeper.test_service import GATE_WAS, Answers, journal, looks, settings
from tests.stream_keeper.test_watch import A, B, C, held

DARK = ("nats-2", "nats-3")


def looked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seen: dict[float, watch.View]) -> Keeper:
    keeper = Keeper(replace(settings(tmp_path), look_only=True))
    looks(monkeypatch, *seen.values())
    for now in seen:
        asyncio.run(keeper.tick(cast(Client, Answers()), now))
    return keeper


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_kept_stream_whose_every_copy_is_on_silent_servers_is_named_once_and_again_by_a_keeper_that_starts_then(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = view(stream("KV_kept", leader="nats-1"), stream("KV_hub-leases", leader="nats-2"))
    dark = view(stream("KV_kept", leader="nats-1"), silent=DARK)

    looked(tmp_path, monkeypatch, {0.0: whole, 1.0: dark, 5.0: dark, 9.0: dark})

    assert journal(tmp_path) == [("", "silent"), ("", "silent"), ("KV_hub-leases", "copies out of sight")]
    unseen = lines(tmp_path)[2]
    assert (unseen["seen"], unseen["wanted"], unseen["silent"], unseen["alert"]) == ([], 3, list(DARK), True)

    looked(tmp_path, monkeypatch, {0.0: dark, 4.0: dark})

    assert journal(tmp_path)[3:] == [("", "silent"), ("", "silent"), ("KV_hub-leases", "copies out of sight")]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_stream_that_is_gone_while_every_server_answers_is_forgotten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    whole = view(stream("KV_kept", leader="nats-1"), stream("KV_hub-leases", leader="nats-2"))
    without = view(stream("KV_kept", leader="nats-1"))
    dark = view(stream("KV_kept", leader="nats-1"), silent=DARK)

    looked(tmp_path, monkeypatch, {0.0: whole, 1.0: without, 2.0: dark, 6.0: dark})

    assert journal(tmp_path) == [("", "silent"), ("", "silent")]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_name_two_accounts_hold_is_no_stream_of_the_view_and_is_written_down_once_with_its_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    twice = {("SWARM", "KV_kept"): held(B, 14), ("OTHER", "KV_kept"): held("", 9), ("SWARM", "KV_names"): held(B, 3)}
    read = watch.joined({A: (C, twice, {}), B: (C, {("SWARM", "KV_names"): held(B, 3)}, {})})

    assert sorted(read.streams) == ["KV_names"] and read.twice == ("KV_kept",)
    assert watch.joined({A: (C, {("SWARM", "KV_names"): held(B, 3)}, {})}).twice == ()

    seen = replace(view(stream("KV_names", leader="nats-1")), twice=("KV_kept",))
    looked(tmp_path, monkeypatch, {0.0: seen, 3.0: seen, 8.0: seen})

    assert journal(tmp_path) == [("KV_kept", "same name in two accounts")]
    assert lines(tmp_path)[0]["alert"] is True


def test_a_page_that_names_no_number_of_records_a_subject_reads_as_a_history() -> None:
    said = held("", 14) | {"config": {"num_replicas": 3, "max_msgs_per_subject": None}}

    assert watch.joined({A: (C, {("$G", "KV_kept"): said}, {})}).streams["KV_kept"].history is True


@pytest.mark.feature("keeper-refuses-a-stream-that-keeps-a-history")
def test_the_lead_is_handed_home_while_a_refused_stream_stays_without_a_leader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keeper, handed = Keeper(replace(settings(tmp_path), lead_on="nats-2")), list[tuple[str, str]]()

    async def hand(client: Answers, monitors: object, name: str, server: str) -> bool:
        handed.append((name, server))
        return True

    monkeypatch.setattr(lead, "hand", hand)
    refused = replace(stream("AGENTIHOOKS_EVENTS"), history=True)
    seen = view(stream("KV_kept", leader="nats-1"), refused)
    looks(monkeypatch, seen, seen)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, Answers()), now))

    assert handed == [("KV_kept", "nats-2")] * 2
    assert journal(tmp_path) == [
        ("KV_kept", "lead handed"),
        ("AGENTIHOOKS_EVENTS", "refused"),
        ("KV_kept", "lead handed"),
    ]


@pytest.mark.feature("keeper-finds-its-streams-from-the-servers")
def test_a_stream_that_waits_for_a_copy_out_of_sight_keeps_the_gate_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Keeper(settings(tmp_path)).remember(GATE_WAS)
    keeper, client = Keeper(settings(tmp_path)), Answers()

    async def last(client: Answers, stream: str, subject: str) -> mend.Record:
        return HELD

    monkeypatch.setattr(mend, "last", last)
    short = view(stream("KV_kept", leader="nats-1"), stream("KV_hub-leases", seen=2), silent=("nats-3",))
    looks(monkeypatch, short, short)

    for now in (0.0, 3.0):
        asyncio.run(keeper.tick(cast(Client, client), now))

    assert client.written == [] and (tmp_path / "rescue" / service.GATE).exists()
    assert journal(tmp_path) == [("", "silent"), ("KV_hub-leases", "waits")]
