"""The merge pass writes one log line a pass with the count and seconds of each of its parts, whatever ends it, and the
registered fresh session check asks the installed merge pass and engine for their lines."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import pass_time_told
from scripts.swarm import fresh_proof, linked_issues, name_wait, ready
from scripts.swarm.ledger_events import PullRequest
from tests.swarm.test_ready import HEAD, MERGED, NOW, URL, merging

_fixtures = merging
pytestmark = pytest.mark.unit
COMMIT = f"https://github.com/o/r/commit/{HEAD}"
LANDED, BROKEN, BEHIND = f"{URL}1", f"{URL}2", f"{URL}3"
OPEN = PullRequest("OPEN", None, 1, False, True, head=HEAD)
CONFLICTING = PullRequest(
    "OPEN", None, 1, False, True, head=HEAD, mergeable="CONFLICTING", merge_problem="conflicts with dev"
)
FRESH = {"state": "open", "awaiting": fresh_proof.FRESH, "pr_url": COMMIT}
ROWS: dict[str, dict[str, Any]] = {
    "named": {**FRESH, fresh_proof.FIELD: "a-check"},
    "also-named": {**FRESH, fresh_proof.FIELD: "a-check"},
    "unnamed": FRESH,
    "landed": {"state": "pr", "kind": "code", "pr_url": LANDED},
    "broken": {"state": "pr", "kind": "code", "pr_url": BROKEN},
    "behind": {"state": "claimed", "depends_on": ["landed"], "pr_url": BEHIND},
}
COSTS = {"a-check": 7.0, "": 1.0, LANDED: 3.0, BROKEN: 5.0, BEHIND: 11.0, URL: 13.0}


class Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.looked: set[str] = set()

    def __call__(self) -> float:
        return self.now

    def spend(self, on: str) -> None:
        self.now += COSTS[on]

    def look(self, url: str) -> None:
        """Spend the cost of ``url`` at its first look only."""
        if url not in self.looked:
            self.looked.add(url)
            self.spend(url)


def told(capsys: pytest.CaptureFixture[str]) -> list[dict[str, Any]]:
    """The parts lines the merge pass wrote to stderr."""
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith("{")]
    return [line for line in lines if line["event"] == "swarm_merge_pass_parts"]


@pytest.fixture
def clock(merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Clock:  # noqa: F811
    clock = Clock()
    merging.rows.update({name: {"id": name, "claimed_by": "", **row} for name, row in ROWS.items()})
    merging.pulls.update({LANDED: MERGED, BROKEN: CONFLICTING, BEHIND: OPEN})

    def require(redis: Any, slug: str, row: dict[str, Any]) -> str:
        clock.spend(row.get(fresh_proof.FIELD) or "")
        return "it waits"

    def landed(redis: Any, slug: str, row: dict[str, Any]) -> str:
        return ""

    def settle(url: str, finished: list[str], view: Any) -> list[str]:
        clock.spend(url)
        return []

    def asked(store: Any, slug: str, row: dict[str, Any]) -> bool:
        return False

    monkeypatch.setattr(ready, "monotonic", clock, raising=False)
    monkeypatch.setattr(fresh_proof, "require", require)
    monkeypatch.setattr(fresh_proof, "require_landed", landed)
    monkeypatch.setattr(linked_issues, "settle", settle)
    monkeypatch.setattr(name_wait, "asked", asked)
    return clock


def run(merging: SimpleNamespace, clock: Clock) -> list[str]:  # noqa: F811
    def github(url: str) -> PullRequest | None:
        if url == URL:
            clock.look(url)
        return merging.pulls.get(url)

    def reread(url: str) -> PullRequest | None:
        clock.look(url)
        return merging.pulls.get(url)

    return ready.merge_pass(ready.Pass(merging.store, "sw", merging.ledger, github, reread, NOW), merging.rows)


@pytest.mark.feature("pass-time-told")
def test_a_pass_with_a_task_in_each_part_names_the_count_and_seconds_of_all_parts(
    merging: SimpleNamespace,  # noqa: F811
    clock: Clock,
    capsys: pytest.CaptureFixture[str],
) -> None:
    capsys.readouterr()
    assert f"task landed done, {LANDED} merged" in run(merging, clock)
    assert told(capsys) == [
        {
            "event": "swarm_merge_pass_parts",
            "slug": "sw",
            "wall_s": 47.0,
            "parts": {
                "named landed fixes": {"count": 2, "seconds": 14.0},
                "unnamed landed fixes": {"count": 1, "seconds": 1.0},
                "merged pull requests": {"count": 1, "seconds": 3.0},
                "unmergeable pull requests": {"count": 1, "seconds": 5.0},
                "advances": {"count": 1, "seconds": 13.0},
                "dependents": {"count": 1, "seconds": 11.0},
            },
        }
    ]


@pytest.mark.feature("pass-time-told")
def test_a_pass_with_no_task_in_any_part_still_names_them_all_at_zero(
    merging: SimpleNamespace,  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    del merging.rows["t1"]
    capsys.readouterr()
    assert merging.run() == []
    (line,) = told(capsys)
    assert len(line["parts"]) == 6
    assert all(part == {"count": 0, "seconds": 0.0} for part in line["parts"].values())


@pytest.mark.feature("pass-time-told")
def test_a_pass_that_raises_still_writes_the_parts_it_reached(
    merging: SimpleNamespace,  # noqa: F811
    clock: Clock,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused(url: str, finished: list[str], view: Any) -> list[str]:
        clock.spend(url)
        raise OSError("the ledger is gone")

    monkeypatch.setattr(linked_issues, "settle", refused)
    capsys.readouterr()
    with pytest.raises(OSError, match="the ledger is gone"):
        run(merging, clock)
    (line,) = told(capsys)
    assert line["parts"]["merged pull requests"] == {"count": 1, "seconds": 3.0}
    assert line["parts"]["dependents"] == {"count": 0, "seconds": 0.0}


@pytest.mark.feature("pass-time-told")
def test_the_registered_check_fails_once_either_line_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.tick import engine

    assert fresh_proof.CHECKS["pass-time-told"] is pass_time_told.told
    assert pass_time_told.told()
    with monkeypatch.context() as patched:
        patched.setattr(engine, "WATCHED", frozenset())
        assert not pass_time_told.told()
    monkeypatch.setattr(ready, "PARTS_EVENT", "other")
    assert not pass_time_told.told()


@pytest.mark.feature("merge-pass-refused-write")
def test_a_refused_row_keeps_prior_actions_and_continues_with_the_next(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm.ledger_client import LedgerRefused

    visited: list[str] = []

    def close(run: ready.Pass, rows: Any, row: dict[str, Any], closed: set[str]) -> list[str]:
        visited.append(row["id"])
        if row["id"] == "refused":
            raise LedgerRefused("proof has not arrived")
        return [f"closed {row['id']}"]

    monkeypatch.setattr(ready, "_close_fresh", close)
    rows = {name: {"id": name, "awaiting": fresh_proof.FRESH} for name in ("first", "refused", "last")}
    run = ready.Pass(object(), "sw", object(), lambda url: None, lambda url: None, 0)
    actions = ready.merge_pass(run, rows)
    assert visited == ["first", "refused", "last"]
    assert actions[0] == "closed first"
    assert actions[-1] == "closed last"
    assert any("refused" in action and "proof has not arrived" in action for action in actions)
    (line,) = told(capsys)
    assert line["refusals"] == [{"task": "refused", "reason": "proof has not arrived"}]


@pytest.mark.feature("merge-pass-stops-at-budget")
def test_a_spent_deadline_starts_no_row_and_each_next_pass_resumes_the_remaining_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.tick.deadline import Deadline
    from tests.store_double import StoreDouble

    now = [0.0]
    finished: list[str] = []
    store = ready.RedisStore(StoreDouble())
    rows = {str(index): {"id": str(index), "state": "pr", "awaiting": fresh_proof.FRESH} for index in range(5)}

    def close(run: ready.Pass, snapshot: Any, row: dict[str, Any], closed: set[str]) -> list[str]:
        now[0] += 2.0
        finished.append(row["id"])
        rows[row["id"]].update(state="done", awaiting="")
        closed.add(row["id"])
        return [f"closed {row['id']}"]

    def play(seconds: float) -> list[str]:
        run = ready.Pass(store, "sw", object(), lambda url: None, lambda url: None, 0)
        snapshot = {key: dict(row) for key, row in rows.items()}
        return ready.merge_pass(run, snapshot, Deadline(now[0] + seconds, lambda: now[0]))

    monkeypatch.setattr(ready, "_close_fresh", close)
    assert play(0.0) == []
    assert finished == []
    for index in range(5):
        assert play(1.0) == [f"closed {index}"]
        assert finished == [str(value) for value in range(index + 1)]
    assert play(1.0) == []
    rows["new"] = {"id": "new", "state": "pr", "awaiting": fresh_proof.FRESH}
    assert play(1.0) == ["closed new"]
    assert finished == ["0", "1", "2", "3", "4", "new"]


@pytest.mark.feature("merge-pass-stops-at-budget")
def test_resumption_skips_removed_rows_and_keeps_omitted_rows_ahead_of_new_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.tick.deadline import Deadline
    from tests.store_double import StoreDouble

    now = [0.0]
    visited: list[str] = []
    store = ready.RedisStore(StoreDouble())
    run = ready.Pass(store, "sw", object(), lambda url: None, lambda url: None, 0)
    rows = {name: {"id": name, "awaiting": fresh_proof.FRESH} for name in ("gone", "first", "last")}

    def close(run: ready.Pass, rows: Any, row: dict[str, Any], closed: set[str]) -> list[str]:
        visited.append(row["id"])
        now[0] += 2.0
        return []

    monkeypatch.setattr(ready, "_close_fresh", close)
    ready.merge_pass(run, rows, Deadline(0.0, lambda: now[0]))
    changed = {name: rows.get(name, {"id": name, "awaiting": fresh_proof.FRESH}) for name in ("new", "last", "first")}
    ready.merge_pass(run, changed, Deadline(1.0, lambda: now[0]))
    ready.merge_pass(run, changed, Deadline(3.0, lambda: now[0]))
    assert visited == ["first", "last"]


@pytest.mark.feature("merge-pass-stops-at-budget")
def test_dependent_notifications_left_by_a_spent_deadline_are_finished_next_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.tick.deadline import Deadline
    from tests.store_double import StoreDouble

    now = [0.0]
    notified: list[str] = []
    store = ready.RedisStore(StoreDouble())
    run = ready.Pass(store, "sw", object(), lambda url: None, lambda url: None, 0)
    rows = {"closed": {"id": "closed", "awaiting": fresh_proof.FRESH}, "dependent": {"id": "dependent"}}

    def close(run: ready.Pass, rows: Any, row: dict[str, Any], closed: set[str]) -> list[str]:
        closed.add(row["id"])
        now[0] += 2.0
        return []

    def dependents(run: ready.Pass, rows: Any, closed: set[str], parts: Any) -> list[str]:
        if "closed" in closed and "dependent" in rows:
            notified.append("dependent")
        return []

    monkeypatch.setattr(ready, "_close_fresh", close)
    monkeypatch.setattr(ready, "_dependents", dependents)
    ready.merge_pass(run, rows, Deadline(1.0, lambda: now[0]))
    assert notified == []
    ready.merge_pass(run, rows, Deadline(3.0, lambda: now[0]))
    assert notified == ["dependent"]
