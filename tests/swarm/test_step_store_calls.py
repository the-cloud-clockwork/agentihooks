import json
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.records import Record, Records
from scripts.swarm import timing
from scripts.tick import pool

pytestmark = pytest.mark.unit

WAIT_S = 0.02


def reader(answer: Callable[[], Any]) -> Records:
    def run(call: Any) -> Any:
        call.close()
        time.sleep(WAIT_S)
        return answer()

    return Records(SimpleNamespace(_config=SimpleNamespace(credentials=None)), "proof", run)


@pytest.fixture
def records() -> Records:
    return reader(lambda: ([None], True))


def finished(capsys: pytest.CaptureFixture[str]) -> dict[str, dict[str, Any]]:
    rows = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    return {row["step"]: row for row in rows if row["phase"] == "finished"}


@pytest.mark.feature("swarm-tick-store-calls")
def test_a_step_names_its_store_requests_and_the_time_it_waited_on_them(
    records: Records, capsys: pytest.CaptureFixture[str]
) -> None:
    with timing.tick("sw"), timing.step("reads"):
        assert [records.get("one"), records.get("two")] == [Record(None, 0)] * 2
    row = finished(capsys)["reads"]
    assert row["store_calls"] == 2
    assert 2 * WAIT_S <= row["store_s"] <= row["wall_s"]


@pytest.mark.feature("swarm-tick-store-calls")
def test_a_step_without_a_store_request_names_none(capsys: pytest.CaptureFixture[str]) -> None:
    with timing.tick("sw"), timing.step("idle"):
        pass
    assert not {"store_calls", "store_s"} & finished(capsys)["idle"].keys()


@pytest.mark.feature("swarm-tick-store-calls")
def test_requests_of_nested_steps_and_fanned_out_work_count_in_the_step_around_them(
    records: Records, capsys: pytest.CaptureFixture[str]
) -> None:
    with timing.tick("sw"), pool.running(workers=2), timing.step("outer"):
        records.get("before")
        with timing.step("inner"):
            pool.fan_out(records.get, ["one", "two", "three"])
        records.get("after")
    rows = finished(capsys)
    assert (rows["inner"]["store_calls"], rows["outer"]["store_calls"]) == (3, 5)
    assert rows["outer"]["store_s"] >= rows["inner"]["store_s"] + 2 * WAIT_S


@pytest.mark.feature("swarm-tick-store-calls")
def test_a_request_that_failed_counts(capsys: pytest.CaptureFixture[str]) -> None:
    def refused() -> Any:
        raise ConnectionError

    with pytest.raises(ConnectionError), timing.tick("sw"), timing.step("cut"):
        reader(refused).get("one")
    row = finished(capsys)["cut"]
    assert (row["outcome"], row["store_calls"]) == ("error", 1)
    assert row["store_s"] >= WAIT_S
