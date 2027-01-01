"""A merge pass asks GitHub about the landings that have no kept answer last, within a share of its budget, and goes on
with the next one in the next pass, so every other close goes on beside them."""

import json
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import landing_question_bounded
from scripts.swarm import fresh_proof, linked_issues, merge_queue, ready, tests_only_proof
from scripts.swarm import store as stores
from scripts.swarm.store import SwarmError
from scripts.tick.deadline import Deadline
from tests.store_double import StoreDouble
from tests.swarm.test_ready import MERGED, NOW, URL, merging

_fixtures = merging
pytestmark = pytest.mark.unit
BUDGET, COST = 60.0, 8.0
CHECK = "fresh-receipt-rule"
LANDED = f"{URL}1"
SLOW = [f"slow-{number:02d}" for number in range(20)]


def commit(number: int) -> str:
    return f"https://github.com/{fresh_proof.PACKAGE}/commit/{number:040x}"


class Play:
    """Merge passes of one budget over a clock that only a question to GitHub moves."""

    def __init__(self, merging: SimpleNamespace) -> None:  # noqa: F811
        self.merging, self.now, self.asked = merging, 0.0, list[str]()
        self.answer: Callable[[], Any] = lambda: {"files": [{"filename": "runtime.json"}]}

    def rest(self, path: str, run: Any) -> Any:
        self.now += COST
        sha = path.partition("/commits/")[2][:40]
        self.asked.append(SLOW[int(sha, 16)])
        return self.answer()

    def run(self, seconds: float = BUDGET) -> list[str]:
        pulls = self.merging.pulls.get
        run = ready.Pass(self.merging.store, "sw", self.merging.ledger, pulls, pulls, NOW)
        rows = {name: dict(row) for name, row in self.merging.rows.items()}
        return ready.merge_pass(run, rows, Deadline(self.now + seconds, lambda: self.now))


@pytest.fixture
def play(merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Play:  # noqa: F811
    """Twenty landings nobody asked about yet, each slow to ask, ahead of one merged pull request."""
    played, kept = Play(merging), StoreDouble()
    merging.rows.clear()
    for number, name in enumerate(SLOW):
        row = {"id": name, "state": "open", "claimed_by": "", "awaiting": fresh_proof.FRESH, "pr_url": commit(number)}
        merging.rows[name] = {**row, fresh_proof.FIELD: CHECK}
    merging.rows["landed"] = {"id": "landed", "state": "pr", "kind": "code", "claimed_by": "", "pr_url": LANDED}
    merging.pulls[LANDED] = MERGED

    def shared() -> StoreDouble:
        return kept

    def landed(redis: Any, slug: str, row: dict[str, Any]) -> str:
        return ""

    def settle(url: str, finished: list[str], view: Any) -> list[str]:
        return []

    monkeypatch.setattr(stores, "shared_client", shared)
    monkeypatch.setattr(merge_queue, "rest", played.rest)
    monkeypatch.setattr(fresh_proof, "require_landed", landed)
    monkeypatch.setattr(linked_issues, "settle", settle)
    return played


@pytest.mark.feature("landing-question-bounded")
def test_a_merged_row_closes_in_the_first_pass_beside_twenty_slow_landings(play: Play) -> None:
    assert f"task landed done, {LANDED} merged" in play.run()
    assert play.asked == SLOW[:3]
    assert play.now < BUDGET


@pytest.mark.feature("landing-question-bounded")
def test_every_slow_landing_is_judged_once_after_some_passes(play: Play) -> None:
    for _ in range(7):
        play.run()
    assert play.asked == SLOW
    pending = play.merging.store.redis.hgetall(fresh_proof.PENDING)
    assert {json.loads(entry)["task"] for entry in pending.values()} == set(SLOW)
    play.run()
    assert play.asked == SLOW


@pytest.mark.feature("landing-question-bounded")
def test_a_landing_github_never_answers_goes_behind_the_others(play: Play) -> None:
    def silent() -> Any:
        raise SwarmError("GitHub API: timed out")

    play.answer = silent
    for _ in range(8):
        play.run()
    assert play.asked == [*SLOW, *SLOW[:4]]


@pytest.mark.feature("landing-question-bounded")
def test_a_landing_whose_receipt_passed_closes_first_and_is_never_asked_about(play: Play) -> None:
    last = play.merging.rows[SLOW[-1]]
    receipt = {"passed": True, "check": CHECK, "pr_url": last["pr_url"], "started_ms": 2, "published_ms": 1}
    play.merging.store.redis.hset(fresh_proof.RECEIPTS, fresh_proof.field_key("sw", last["id"]), json.dumps(receipt))
    assert f"task {last['id']} done, a fresh session showed its fix" in play.run()
    assert play.asked == SLOW[:3]


@pytest.mark.feature("landing-question-bounded")
def test_a_pass_that_spends_its_budget_on_other_rows_keeps_the_landings_for_the_next(play: Play) -> None:
    play.run(0.0)
    assert play.asked == []
    play.run(1.0)
    play.run(1.0)
    assert play.asked == SLOW[:2]


@pytest.mark.feature("landing-question-bounded")
@pytest.mark.parametrize("cut", [False, True], ids=["pass ended", "pass raised"])
def test_the_dependents_of_a_landing_closed_after_its_question_are_told_in_the_next_pass(
    play: Play, monkeypatch: pytest.MonkeyPatch, cut: bool
) -> None:
    told: list[str] = []

    def shown(task: dict[str, Any], read: Callable[[str], Any]) -> str:
        read(f"repos/o/r/commits/{task['pr_url'].rpartition('/')[2]}")
        return ""

    def dependents(run: ready.Pass, rows: Any, closed: set[str], parts: Any) -> list[str]:
        told.extend(name for name in rows if closed.intersection(rows[name].get("depends_on") or []))
        return []

    monkeypatch.setattr(tests_only_proof, "require", shown)
    monkeypatch.setattr(ready, "_dependents", dependents)
    play.merging.rows["behind"] = {"id": "behind", "state": "claimed", "depends_on": [SLOW[0]]}
    if cut:

        def broken(url: str, finished: list[str], view: Any) -> list[str]:
            if SLOW[0] in finished:
                raise OSError("GitHub is gone")
            return []

        with monkeypatch.context() as patched:
            patched.setattr(linked_issues, "settle", broken)
            with pytest.raises(OSError, match="GitHub is gone"):
                play.run()
    else:
        assert f"task {SLOW[0]} done, a fresh session showed its fix" in play.run()
    assert play.merging.rows[SLOW[0]]["state"] == "done"
    assert told == []
    play.run()
    assert told == ["behind"]


@pytest.mark.feature("landing-question-bounded")
def test_a_landing_asked_last_counts_once_in_the_parts_line(play: Play, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    play.run()
    (line,) = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith('{"event"')]
    assert line["parts"][ready.NAMED]["count"] == 3


@pytest.mark.feature("landing-question-bounded")
def test_the_registered_check_fails_once_landings_are_asked_in_their_turn(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["landing-question-bounded"] is landing_question_bounded.holds
    assert landing_question_bounded.holds()
    monkeypatch.setattr(ready, "LANDING_SHARE", 1.0)
    assert not landing_question_bounded.holds()
