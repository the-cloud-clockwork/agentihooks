"""A merge pass asks the ledger again to close a fix it refused for a check its build lacks only once the task or the
running build changed."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import merge_refusal_kept
from scripts.swarm import fresh_proof, linked_issues, ready
from scripts.swarm.ledger_client import LedgerRefused
from scripts.tick.deadline import Deadline
from tests.swarm.test_ready import NOW, merging

_fixtures = merging
pytestmark = pytest.mark.unit
CHECK = "fresh-receipt-rule"
COMMIT = f"https://github.com/{fresh_proof.PACKAGE}/commit/{'a' * 40}"
REFUSAL = f"ledger sw refused: a fix {fresh_proof.NAMELESS}: {CHECK} {fresh_proof.UNBUILT}"


class Play:
    """Merge passes over one landed fix whose receipt passed and whose close the ledger refuses."""

    def __init__(self, merging: SimpleNamespace, patched: pytest.MonkeyPatch) -> None:  # noqa: F811
        self.merging, self.patched = merging, patched
        self.closes: list[str] = []
        self.refusal = REFUSAL
        self.written = merging.ledger.update_task
        merging.ledger.update_task = self.update_task
        self.row: dict[str, Any] = {"id": "t1", "state": "open", "claimed_by": "", "awaiting": fresh_proof.FRESH}
        self.row.update({"pr_url": COMMIT, fresh_proof.FIELD: CHECK})
        merging.rows.clear()
        merging.rows["t1"] = self.row

    def update_task(self, slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> Any:
        self.closes.append(task_id)
        if self.refusal:
            raise LedgerRefused(self.refusal)
        return self.written(slug, task_id, fields, **guards)

    def prove(self) -> None:
        receipt = {"passed": True, "check": CHECK, "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
        self.merging.store.redis.hset(fresh_proof.RECEIPTS, "sw/t1", json.dumps(receipt))

    def serve(self, *names: str) -> None:
        def served(kept_s: float = 0.0) -> frozenset[str]:
            return frozenset(names)

        self.patched.setattr(fresh_proof, "served", served)

    def run(self, bounded: bool = True) -> list[str]:
        pulls = self.merging.pulls.get
        run = ready.Pass(self.merging.store, "sw", self.merging.ledger, pulls, pulls, NOW)
        return ready.merge_pass(run, {"t1": dict(self.row)}, Deadline(60.0, lambda: 0.0) if bounded else None)


@pytest.fixture
def play(merging: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Play:  # noqa: F811
    def settle(url: str, finished: list[str], view: Any) -> list[str]:
        return []

    played = Play(merging, monkeypatch)
    monkeypatch.setattr(linked_issues, "settle", settle)
    played.serve("old")
    played.prove()
    return played


@pytest.mark.parametrize("bounded", [True, False])
@pytest.mark.feature("merge-refusal-kept")
def test_a_second_pass_with_nothing_changed_makes_no_close_call(play: Play, bounded: bool) -> None:
    for _ in range(3):
        play.run(bounded)
    assert play.closes == ["t1"]


@pytest.mark.feature("merge-refusal-kept")
def test_a_changed_build_makes_one_close_call_and_closes_once_it_holds_the_check(play: Play) -> None:
    play.run()
    play.serve("old", "newer")
    play.run()
    play.run()
    assert play.closes == ["t1"] * 2
    play.serve("old", "newer", CHECK, "newest")
    play.refusal = ""
    assert play.run() == ["task t1 done, a fresh session showed its fix"]
    assert play.closes == ["t1"] * 3


@pytest.mark.feature("merge-refusal-kept")
def test_a_new_revision_with_the_same_checks_makes_one_close_call(play: Play) -> None:
    for revision in ("b" * 40, "c" * 40):
        play.patched.setattr(fresh_proof, "revision", lambda found=revision: found)
        play.run()
        play.run()
    assert play.closes == ["t1"] * 2


@pytest.mark.feature("merge-refusal-kept")
def test_a_changed_task_makes_one_close_call(play: Play) -> None:
    play.run()
    play.row["comments_count"] = 1
    play.run()
    play.run()
    assert play.closes == ["t1"] * 2


@pytest.mark.feature("merge-refusal-kept")
def test_a_fix_its_tests_alone_may_close_is_asked_again_after_a_refusal(play: Play) -> None:
    def shown(redis: Any, slug: str, task: dict[str, Any]) -> str:
        return ""

    play.merging.store.redis.delete(fresh_proof.RECEIPTS)
    play.patched.setattr(fresh_proof, "require", shown)
    play.run()
    play.refusal = ""
    assert play.run() == ["task t1 done, a fresh session showed its fix"]


@pytest.mark.feature("merge-refusal-kept")
def test_any_other_refusal_is_asked_again(play: Play) -> None:
    play.refusal = "ledger sw refused: its proof has not arrived"
    play.run()
    play.run()
    assert play.closes == ["t1"] * 2


@pytest.mark.feature("merge-refusal-kept")
def test_a_service_that_does_not_answer_keeps_no_refusal(play: Play) -> None:
    def silent(kept_s: float = 0.0) -> None:
        return None

    play.patched.setattr(fresh_proof, "served", silent)
    play.run()
    play.run()
    play.serve("old")
    play.run()
    play.run()
    assert play.closes == ["t1"] * 3


@pytest.mark.feature("merge-refusal-kept")
def test_a_kept_refusal_is_told_in_every_pass_and_counts_as_no_attempt(
    play: Play, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    told = f"task t1 write refused: {REFUSAL}"
    assert [play.run(), play.run()] == [[told], [told]]
    lines = [json.loads(line) for line in capsys.readouterr().err.splitlines() if line.startswith('{"event"')]
    first, second = (line for line in lines if line["event"] == ready.PARTS_EVENT)
    reason = [{"task": "t1", "reason": REFUSAL}]
    assert (first["refusals"], first["parts"][ready.NAMED]["count"]) == (reason, 1)
    assert (second["kept_refusals"], second["parts"][ready.NAMED]["count"]) == (reason, 0)
    assert "kept_refusals" not in first and "refusals" not in second


@pytest.mark.feature("merge-refusal-kept")
def test_the_registered_check_fails_once_the_refusal_is_forgotten(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["merge-refusal-kept"] is merge_refusal_kept.kept
    assert merge_refusal_kept.kept()
    monkeypatch.setattr(fresh_proof, "build", lambda: "")
    assert not merge_refusal_kept.kept()
