import asyncio
from dataclasses import replace
from typing import cast

import pytest
from nats.aio.client import Client

from scripts.stream_keeper import lead, watch

A, B, C = "nats-0", "nats-1", "nats-2"


def stream(*copies: watch.Copy) -> watch.Stream:
    return watch.Stream("KV_kept", "$G", 3, copies)


def waits(server: str, last: int = 14) -> watch.Copy:
    return watch.Copy(server, 5, 1, last, True, 0, 9)


def stands(server: str, last: int = 9) -> watch.Copy:
    return watch.Copy(server, 5, 1, last, False, 9, 9)


def test_only_the_waiting_copies_go_while_a_copy_with_records_can_lead() -> None:
    assert lead.order(stream(waits(C), stands(B), waits(A))) == ((A, C), True)


def test_every_copy_goes_when_all_wait_or_the_one_that_stands_is_empty() -> None:
    assert lead.order(stream(waits(A), waits(B), waits(C))) == ((A, B, C), False)
    assert lead.order(stream(waits(A), stands(B, 0), waits(C))) == ((A, B, C), False)


def test_nothing_is_taken_out_of_a_stream_that_leads_by_the_time_its_copies_are_secured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck = stream(waits(A), stands(B), waits(C))

    async def seen(monitors: dict[str, str], name: str) -> watch.Stream:
        return replace(stuck, leader=B)

    monkeypatch.setattr(lead, "seen", seen)

    assert asyncio.run(lead.lead(cast(Client, None), {}, stuck)) == lead.Led(B, (), True)


def test_a_server_whose_page_is_silent_has_not_said_that_its_copy_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    without = stream(stands(B), waits(C))
    views = [watch.View({"KV_kept": without}, B, (A,)), watch.View({"KV_kept": without}, B, (A,))]
    views.append(watch.View({"KV_kept": without}, B, ()))
    read = list[int]()

    def page(monitors: dict[str, str]) -> watch.View:
        read.append(len(read))
        return views[len(read) - 1]

    monkeypatch.setattr(watch, "read", page)
    monkeypatch.setattr(lead, "AGAIN_S", 0.0)

    assert asyncio.run(lead.gone({}, "KV_kept", A, waits(A))) == without and read == [0, 1, 2]


def test_a_stream_that_does_not_lead_after_its_copies_went_says_which_copies_were_taken_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stuck = stream(waits(A), stands(B), waits(C))

    async def seen(monitors: dict[str, str], name: str) -> watch.Stream:
        return stuck

    async def gone(monitors: dict[str, str], name: str, server: str, before: watch.Copy) -> None:
        return None

    async def ask(client: None, subject: str, body: dict[str, str]) -> dict[str, bool]:
        return {"success": True}

    async def led(monitors: dict[str, str], name: str) -> str:
        raise lead.Refused(f"{name} has no leader")

    for name, double in (("seen", seen), ("gone", gone), ("ask", ask), ("led", led)):
        monkeypatch.setattr(lead, name, double)

    with pytest.raises(lead.Refused, match=r"KV_kept has no leader; taken out were \['nats-0', 'nats-2'\]"):
        asyncio.run(lead.lead(cast(Client, None), {}, stuck))
