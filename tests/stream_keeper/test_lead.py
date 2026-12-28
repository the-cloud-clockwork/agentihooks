import asyncio
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import cast

import nats.errors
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


@pytest.mark.feature("keeper-waits-until-a-copy-is-let-go")
def test_a_copy_is_not_gone_while_a_copy_that_stands_with_records_still_counts_its_server_in_the_group(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dropped = watch.Copy(A, 5, 1, 14)
    counts, let_go = replace(stands(B), peers=(A, C)), replace(stands(B), peers=(C,))
    views = [watch.View({"KV_kept": stream(dropped, one, waits(C))}, B) for one in (counts, counts, let_go)]
    read = list[int]()

    def page(monitors: dict[str, str]) -> watch.View:
        read.append(len(read))
        return views[len(read) - 1]

    monkeypatch.setattr(watch, "read", page)
    monkeypatch.setattr(lead, "AGAIN_S", 0.0)

    assert asyncio.run(lead.gone({}, "KV_kept", A, waits(A))) == views[2].streams["KV_kept"] and read == [0, 1, 2]


def test_a_copy_that_waits_or_holds_nothing_does_not_hold_the_next_removal_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiting, empty = replace(waits(C), peers=(A, B)), replace(stands(B, 0), peers=(A, C))
    view = watch.View({"KV_kept": stream(watch.Copy(A, 5, 1, 14), empty, waiting)}, B)
    read = list[int]()
    monkeypatch.setattr(watch, "read", lambda monitors: read.append(len(read)) or view)
    monkeypatch.setattr(lead, "AGAIN_S", 0.0)

    assert asyncio.run(lead.gone({}, "KV_kept", A, waits(A))) == view.streams["KV_kept"] and read == [0]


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


SETTINGS = {"name": "KV_kept", "num_replicas": 3, "storage": "file"}
OUT, COPIES = "STREAM.PEER.REMOVE.KV_kept", "STREAM.UPDATE.KV_kept"


def refusal(code: int) -> lead.Refused:
    found = lead.Refused(f"the servers said {code}")
    found.code = code
    return found


def silence() -> lead.Refused:
    found = lead.Refused("no answer came")
    found.__cause__ = nats.errors.TimeoutError()
    return found


def no_number() -> lead.Refused:
    return lead.Refused("the servers said no and gave no number")


def servers(
    monkeypatch: pytest.MonkeyPatch,
    refusals: list[int],
    lowering: Callable[[], lead.Refused] = silence,
    late: int = 0,
    answers: int = 3,
    settings: dict[str, object] = SETTINGS,
) -> SimpleNamespace:
    """Doubles for the pages and the servers of a stream whose older copy stands beside two that wait: the removals
    are refused with `refusals` in turn, the lowering is answered with `lowering`, the pages show one copy `late`
    looks after it was asked for, and the stream answers the raise with `answers` copies."""
    stuck = replace(stream(waits(A), stands(B), waits(C)), settings=settings)
    sent, told, looks = list[tuple[str, object]](), list[tuple[str, object]](), list[int]()

    async def seen(monitors: dict[str, str], name: str) -> watch.Stream:
        looks.append(len(sent))
        at_one = sent[-1:] == [(COPIES, settings | {"num_replicas": 1})] and looks.count(len(sent)) > late
        return replace(stuck, wanted=1) if at_one else stuck

    async def gone(monitors: dict[str, str], name: str, server: str, before: watch.Copy) -> None:
        return None

    async def led(monitors: dict[str, str], name: str) -> str:
        return B

    async def ask(client: None, subject: str, body: dict[str, object], wait_s: float = 0.0) -> dict[str, object]:
        sent.append((subject, body))
        if subject == OUT and refusals:
            raise refusal(refusals.pop(0))
        if subject == COPIES and body["num_replicas"] == 1:
            raise lowering()
        return {"success": True, "config": {"num_replicas": answers}}

    for name, double in (("seen", seen), ("gone", gone), ("ask", ask), ("led", led), ("AGAIN_S", 0.0)):
        monkeypatch.setattr(lead, name, double)
    return SimpleNamespace(
        stuck=stuck, sent=sent, told=told, looks=looks, tell=lambda step, said: told.append((step, said))
    )


@pytest.mark.feature("keeper-needs-no-spare-server")
def test_a_stream_is_set_to_one_copy_when_no_other_server_can_take_a_copy_and_back_to_its_own_once_it_leads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    way = servers(monkeypatch, [lead.NO_PLACE])

    found = asyncio.run(lead.lead(cast(Client, None), {}, way.stuck, way.tell))

    assert found == lead.Led(B, (A, C), True)
    assert way.sent == [
        (OUT, {"peer": A}),
        (COPIES, SETTINGS | {"num_replicas": 1}),
        (OUT, {"peer": A}),
        (OUT, {"peer": C}),
        (COPIES, SETTINGS),
    ]
    assert way.told == [("lowered", {"copies": 1, "of": 3}), ("raised", {"copies": 3})]


def test_a_stream_keeps_its_copies_while_the_servers_have_another_server_for_each_copy_taken_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    way = servers(monkeypatch, [])

    found = asyncio.run(lead.lead(cast(Client, None), {}, way.stuck, way.tell))

    assert (found, way.told) == (lead.Led(B, (A, C), True), [])
    assert way.sent == [(OUT, {"peer": A}), (OUT, {"peer": C})]


@pytest.mark.feature("keeper-needs-no-spare-server")
@pytest.mark.parametrize(
    ("refusals", "lowering", "asked"),
    [
        ([10008], silence, [OUT]),
        ([lead.NO_PLACE, lead.NO_PLACE], silence, [OUT, COPIES, OUT]),
        ([lead.NO_PLACE], lambda: refusal(10052), [OUT, COPIES]),
        ([lead.NO_PLACE], no_number, [OUT, COPIES]),
    ],
)
def test_a_refusal_the_one_copy_does_not_end_stops_the_way_and_nothing_more_is_asked(
    monkeypatch: pytest.MonkeyPatch, refusals: list[int], lowering: Callable[[], lead.Refused], asked: list[str]
) -> None:
    way = servers(monkeypatch, refusals, lowering)

    with pytest.raises(lead.Refused, match="the servers said"):
        asyncio.run(lead.lead(cast(Client, None), {}, way.stuck))

    assert [subject for subject, _ in way.sent] == asked


@pytest.mark.feature("keeper-needs-no-spare-server")
def test_a_stream_that_does_not_answer_with_its_own_copies_again_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    way = servers(monkeypatch, [lead.NO_PLACE], answers=1)

    with pytest.raises(lead.Refused, match="KV_kept holds 1 of its 3 copies"):
        asyncio.run(lead.lead(cast(Client, None), {}, way.stuck, way.tell))

    assert way.told == [("lowered", {"copies": 1, "of": 3})]


def test_a_stream_whose_settings_no_page_showed_is_not_set_to_one_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    way = servers(monkeypatch, [lead.NO_PLACE], settings={})

    with pytest.raises(lead.Refused, match="the servers said 10075"):
        asyncio.run(lead.lead(cast(Client, None), {}, way.stuck, way.tell))

    assert (way.sent, way.told) == ([(OUT, {"peer": A})], [])


def test_the_copy_is_asked_for_again_when_the_pages_show_one_copy_and_after_pages_that_never_do(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown = servers(monkeypatch, [lead.NO_PLACE], late=2)
    asyncio.run(lead.lead(cast(Client, None), {}, shown.stuck))
    monkeypatch.setattr(lead, "SHOWN_S", 0.0)
    never = servers(monkeypatch, [lead.NO_PLACE], late=99)
    asyncio.run(lead.lead(cast(Client, None), {}, never.stuck))

    assert (shown.looks, never.looks) == ([0, 2, 2, 2], [0])
    assert [subject for subject, _ in shown.sent] == [OUT, COPIES, OUT, OUT, COPIES]
    assert [subject for subject, _ in never.sent] == [OUT, COPIES, OUT, OUT, COPIES]
