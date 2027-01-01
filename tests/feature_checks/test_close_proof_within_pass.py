"""The close proof of one landing ends inside the merge pass, and goes on from its kept answers in the next ones."""

import contextlib
import dataclasses
import subprocess
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from scripts.feature_checks.close_proof_within_pass import BUDGET, LANDED, PAGES, QUICK, SLOW, Play
from scripts.swarm import fresh_proof, merge_queue, name_wait, ready, tests_only_proof
from scripts.swarm.store import SwarmError
from scripts.tick import deadline as limits
from scripts.tick.deadline import Deadline

pytestmark = pytest.mark.unit

NAME = "close-proof-within-pass"


@pytest.fixture
def play() -> Play:
    played = Play()
    played.land(SLOW)
    return played


@pytest.mark.feature("close-proof-within-pass")
def test_the_registered_check_passes_and_asks_neither_github_nor_the_store() -> None:
    with (
        patch("scripts.swarm.github_reads.rest", side_effect=AssertionError),
        patch("scripts.swarm.store.redis_client", side_effect=AssertionError),
    ):
        assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("close-proof-within-pass")
@pytest.mark.parametrize("planted", ["the limit is not handed on", "no answer is kept"])
def test_the_check_fails_once_a_proof_outlasts_the_pass_or_begins_anew(planted: str) -> None:
    target, name, value = {
        "the limit is not handed on": (ready, "held_to", lambda limit: contextlib.nullcontext()),
        "no answer is kept": (tests_only_proof, "lasting", lambda task, read: read),
    }[planted]
    with patch.object(target, name, value):
        assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("close-proof-within-pass")
def test_a_slow_proof_ends_inside_each_pass_and_closes_after_some(play: Play) -> None:
    walls: list[float] = []
    while not play.closed and len(walls) < 12:
        walls.append(play.run())
    assert play.closed == [SLOW]
    assert len(walls) > 1
    assert max(walls) <= BUDGET * ready.LANDING_SHARE
    walked = play.walked()
    assert len(walked) == len(set(walked)) == PAGES + 1


@pytest.mark.feature("close-proof-within-pass")
def test_a_landing_that_arrives_behind_a_slow_one_has_its_turn_in_its_first_pass(play: Play) -> None:
    play.run()
    play.land(QUICK)
    play.run()
    assert play.closed == [QUICK]


@pytest.mark.feature("close-proof-within-pass")
def test_a_proof_begun_late_still_ends_inside_the_budget(play: Play, monkeypatch: pytest.MonkeyPatch) -> None:
    def redraft(run: ready.Pass, row: dict[str, Any]) -> list[str]:
        play.clock[0] += 50.0
        return []

    monkeypatch.setattr(ready, "_redraft", redraft)
    play.rows["other"] = {"id": "other", "state": "open"}
    assert 50.0 < play.run() < BUDGET
    assert play.walked()


@pytest.mark.feature("close-proof-within-pass")
def test_a_landing_no_run_proves_stays_open(play: Play) -> None:
    play.log = ""
    for _ in range(12):
        play.run()
    assert play.closed == []
    assert play.rows[SLOW]["state"] == "open"


@pytest.mark.feature("close-proof-within-pass")
def test_the_command_by_hand_keeps_its_ninety_seconds_and_goes_on(play: Play) -> None:
    def judged() -> tuple[str, float]:
        began = play.clock[0]
        with play.played():
            answer = fresh_proof.require(play.memory, "sw", play.rows[SLOW])
        return answer, play.clock[0] - began

    refused, took = judged()
    assert "did not show in 90 seconds" in refused
    assert took == 90.0
    assert judged()[0] == ""


@pytest.mark.feature("close-proof-within-pass")
def test_the_proof_of_a_merged_pull_request_is_held_to_the_pass_too(
    play: Play, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[float] = []

    def landed(redis: Any, slug: str, row: dict[str, Any]) -> str:
        given.append(limits.nearest(Deadline(play.clock[0] + 90, lambda: play.clock[0])).remaining)
        return "waits"

    monkeypatch.setattr(fresh_proof, "require_landed", landed)
    run = ready.Pass(play.memory, "sw", play, lambda url: None, lambda url: None, 0)
    row = {"id": "merged", "state": "pr", "kind": "code", "pr_url": f"https://github.com/o/r/commit/{LANDED[SLOW]}"}
    play.rows["merged"] = dict(row)
    limit = Deadline(play.clock[0] + 20, lambda: play.clock[0])
    with patch.object(ready.intent, "Verdicts", MagicMock(return_value=MagicMock(read=lambda task_id: None))):
        for held in (None, limit):
            ready._close_merged(  # pyright: ignore[reportPrivateUsage]
                dataclasses.replace(run, proof_ends=held), play.rows, dict(row), set()
            )
    assert given == [90.0, 20.0]


@pytest.mark.feature("close-proof-within-pass")
def test_a_read_of_the_check_names_the_pass_cut_sends_no_message() -> None:
    store = MagicMock()
    with (
        patch.object(fresh_proof, "registered_by", side_effect=SwarmError("timed out")),
        limits.held_to(Deadline(0.0, lambda: 1.0)),
    ):
        assert name_wait.ask(store, "sw", {"id": "t1", "pr_url": "link"}) == []
    assert not store.mock_calls


@pytest.mark.feature("close-proof-within-pass")
@pytest.mark.parametrize(("limit", "given"), [(None, 20), (Deadline(3.5, lambda: 0.0), 4), (Deadline(0, lambda: 1), 0)])
def test_a_github_read_gets_no_more_time_than_the_limit_in_force(
    monkeypatch: pytest.MonkeyPatch, limit: Deadline | None, given: int
) -> None:
    timeouts: list[int] = []

    def run(argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(options["timeout"])
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(merge_queue.run_wait, "backing_off", lambda: False)
    with limits.held_to(limit), contextlib.nullcontext() if given else pytest.raises(SwarmError, match="expired"):
        merge_queue.rest("repos/o/r", run)
    assert timeouts == ([given] if given else [])


@pytest.mark.feature("close-proof-within-pass")
def test_the_limit_in_force_ends_with_its_block() -> None:
    own, short = Deadline.after(90), Deadline.after(5)
    with limits.held_to(short):
        assert limits.nearest(own) is short
        with limits.held_to(None):
            assert limits.nearest(own) is short
        with limits.held_to(own):
            assert limits.nearest(own) is short
        assert limits.nearest(closer := Deadline.after(1)) is closer
    assert limits.nearest(own) is own
