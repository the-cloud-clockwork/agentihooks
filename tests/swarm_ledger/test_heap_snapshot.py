"""The heap read of the ledger server: off by default, the largest allocation places once its setting starts tracing,
refused without a sign in."""

import json
import os
import sys
import time
import tracemalloc
from collections.abc import Callable, Iterator
from typing import Any, cast

import pytest

from tests.swarm_ledger import test_ledger_authority as authority_cases

cases: Any = authority_cases
live = cases.live
crew = cases.crew
server: Any = cases.server
PATH = f"/api/v1/ledgers/{cases.SLUG}/heap"
HERE = "tests/swarm_ledger/test_heap_snapshot.py"
MIB = 1 << 20
Start = Callable[[str | None], list[bool]]


@pytest.fixture
def start(monkeypatch: pytest.MonkeyPatch) -> Iterator[Start]:
    """Run the server's serve command under a setting and say whether tracing was on when it began to serve."""

    def ignored(*_: object) -> None:
        return None

    def run(setting: str | None) -> list[bool]:
        tracing: list[bool] = []
        if setting is None:
            monkeypatch.delenv("LEDGER_HEAP_TRACE", raising=False)
        else:
            monkeypatch.setenv("LEDGER_HEAP_TRACE", setting)
        monkeypatch.setattr(sys, "argv", ["ledger", "--serve"])
        monkeypatch.setattr(server.postgres, "serve_as", ignored)
        monkeypatch.setattr(server.signal, "signal", ignored)
        monkeypatch.setattr(server, "serve", lambda: tracing.append(tracemalloc.is_tracing()))
        server.main()
        return tracing

    yield run
    tracemalloc.stop()


def read(crew: dict[str, Any], **headers: str) -> tuple[int, str]:
    status, body, _ = cases.send(crew, "GET", PATH, **headers)
    return status, cast(bytes, body).decode()


def signed(crew: dict[str, Any]) -> dict[str, str]:
    return cases.agent_headers(crew, cases.WORKER)


@pytest.mark.feature("ledger-heap-snapshot")
def test_a_signed_in_read_names_the_place_of_a_known_block(crew: dict[str, Any], start: Start) -> None:
    assert start("1") == [True]
    held, line = [bytearray(b"heap-secret") * 100_000 for _ in range(8)], sys._getframe().f_lineno
    status, body = read(crew, **signed(crew))
    assert status == 200
    data = json.loads(body)["data"]
    assert data["tracing"] is True
    known = next(place for place in data["places"] if place["frames"] == [f"{HERE}:{line}"])
    assert known["size_bytes"] >= sum(map(len, held))
    assert known["count"] >= len(held)
    sizes = [place["size_bytes"] for place in data["places"]]
    assert sizes == sorted(sizes, reverse=True)
    assert len(sizes) <= 25
    assert data["process"]["pid"] == os.getpid()
    assert data["process"]["rss_bytes"] > sum(map(len, held))
    assert abs(data["at"] / 1000 - time.time()) < 60
    assert "heap-secret" not in body


@pytest.mark.feature("ledger-heap-snapshot")
def test_a_deeper_setting_names_the_callers_with_the_allocating_line_last(crew: dict[str, Any], start: Start) -> None:
    def allocate() -> tuple[bytearray, int]:
        return bytearray(8 * MIB), sys._getframe().f_lineno

    assert start("3") == [True]
    (held, inner), outer = allocate(), sys._getframe().f_lineno
    places = json.loads(read(crew, **signed(crew))[1])["data"]["places"]
    place = next(place for place in places if place["frames"][-1] == f"{HERE}:{inner}")
    assert place["size_bytes"] >= len(held)
    assert place["frames"][-2] == f"{HERE}:{outer}"
    assert len(place["frames"]) == 3


@pytest.mark.feature("ledger-heap-snapshot")
@pytest.mark.parametrize("setting", [None, "", "0", "11", "yes"])
def test_without_the_setting_nothing_is_traced_and_the_read_says_so(
    crew: dict[str, Any], start: Start, setting: str | None
) -> None:
    assert start(setting) == [False]
    status, body = read(crew, **signed(crew))
    assert status == 200
    data = json.loads(body)["data"]
    assert data["tracing"] is False
    assert data["setting"] == "LEDGER_HEAP_TRACE"
    assert "places" not in data
    assert not tracemalloc.is_tracing()


@pytest.mark.feature("ledger-heap-snapshot")
def test_a_read_without_a_sign_in_is_refused(crew: dict[str, Any]) -> None:
    tracemalloc.start()
    try:
        for headers in ({}, {**signed(crew), "X-Ledger-Token": "wrong"}):
            status, body = read(crew, **headers)
            assert status == 403
            assert json.loads(body)["error"]["code"] == "forbidden"
    finally:
        tracemalloc.stop()


@pytest.mark.feature("ledger-heap-snapshot")
def test_a_second_read_is_refused_while_one_copies_the_heap(
    crew: dict[str, Any], start: Start, monkeypatch: pytest.MonkeyPatch
) -> None:
    start("1")
    second: list[int] = []
    take = tracemalloc.take_snapshot

    def reading() -> tracemalloc.Snapshot:
        second.append(read(crew, **signed(crew))[0])
        return take()

    monkeypatch.setattr(tracemalloc, "take_snapshot", reading)
    assert read(crew, **signed(crew))[0] == 200
    assert second == [503]
    assert read(crew, **signed(crew))[0] == 200
