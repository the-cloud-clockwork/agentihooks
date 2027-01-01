"""What a landed commit changed is read from GitHub once and kept in the swarm store, so a later merge pass over the
same waiting landing asks for no commit it already read, while the runs that prove a landing are asked every time."""

from typing import Any

import pytest

from scripts.storage.errors import StoreError
from scripts.swarm import fresh_proof, merge_queue, store, tests_only_proof
from scripts.swarm.store import SwarmError
from tests.store_double import StoreDouble
from tests.swarm.test_tests_only_proof import OLD, SHA, close, proof

_fixture = proof
pytestmark = pytest.mark.unit
COMMIT = f"https://github.com/o/r/commit/{SHA}"
ISSUE = "https://github.com/o/r/issues/42"
TASK = {"id": "t1", "change": "fix", "pr_url": COMMIT}
OWN = {f"{number:040x}": f"tests/swarm/test_own_{number}.py" for number in range(1, 4)}
CHECK = "only-in-the-landing"
REGISTERED = "scripts/feature_checks/registered/only_in_the_landing.py"


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> StoreDouble:
    client = StoreDouble()

    def shared() -> StoreDouble:
        return client

    monkeypatch.setattr(store, "shared_client", shared)
    return client


@pytest.fixture
def landing(
    proof: dict[str, Any],  # noqa: F811
    kept: StoreDouble,
    monkeypatch: pytest.MonkeyPatch,
) -> dict[str, Any]:
    """A landing of tests in four commits of one task, each test run green on dev; ``broken`` names a read that fails."""
    read = fresh_proof._read
    proof["own"], proof["broken"] = dict(OWN), ""
    proof["earlier"] = [{"sha": sha, "commit": {"message": "a part, task t1"}} for sha in OWN]
    proof["record"]["paths"] = ["tests/swarm"]
    proof["log"] += "".join(f"[gw0] [100%] PASSED {path}::test_one\n" for path in OWN.values())

    def answer(path: str) -> Any:
        if proof["broken"] and proof["broken"] in path:
            raise SwarmError("GitHub API: timed out")
        own = next((name for sha, name in proof["own"].items() if f"/commits/{sha}?" in path), "")
        if not own:
            return read(path)
        proof["reads"].append(path)
        return {"files": [{"filename": own}]}

    monkeypatch.setattr(fresh_proof, "_read", answer)
    return proof


def commits(landing: dict[str, Any]) -> list[str]:
    """The reads of commits and of their history since the last call."""
    found = [path for path in landing["reads"] if "/commits" in path]
    landing["reads"].clear()
    return found


@pytest.mark.feature("landed-change-read-once")
def test_a_second_pass_over_a_tests_only_landing_reads_no_commit_and_asks_its_runs(landing: dict[str, Any]) -> None:
    assert close() == ""
    assert len(commits(landing)) == 2 + len(OWN)
    assert close() == ""
    assert any("/actions/workflows/" in path for path in landing["reads"])
    assert commits(landing) == []


@pytest.mark.feature("landed-change-read-once")
def test_a_second_pass_over_a_held_landing_asks_github_nothing(landing: dict[str, Any]) -> None:
    landing["own"][min(OWN)] = "scripts/product.py"
    first = close()
    assert "for scripts/product.py" in first
    assert commits(landing)
    assert close() == first
    assert landing["reads"] == []


@pytest.mark.feature("landed-change-read-once")
@pytest.mark.parametrize("broken", [f"/commits/{SHA}?", "/commits?", f"/commits/{max(OWN)}?"])
def test_a_read_that_failed_is_asked_again(landing: dict[str, Any], broken: str) -> None:
    landing["broken"] = broken
    assert fresh_proof.NAMELESS in close()
    landing["broken"] = ""
    read = set(commits(landing))
    assert close() == ""
    again = commits(landing)
    assert any(broken in path for path in again)
    assert not read & set(again)
    assert len(read) + len(again) == 2 + len(OWN)


@pytest.mark.feature("landed-change-read-once")
@pytest.mark.parametrize(
    "changed",
    [
        {"pr_url": COMMIT.replace(SHA, OLD)},
        {"issue_url": ISSUE},
        {"id": "t2"},
        {"_history_since": 1766534400000},
    ],
    ids=["link", "issue", "task", "history"],
)
def test_a_changed_task_link_is_judged_afresh(landing: dict[str, Any], changed: dict[str, Any]) -> None:
    assert close() == ""
    commits(landing)
    fresh_proof.require(None, "sw", {**TASK, **changed})
    assert commits(landing)


@pytest.mark.feature("landed-change-read-once")
def test_an_answer_of_other_judging_code_is_not_taken(landing: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    assert close() == ""
    commits(landing)
    monkeypatch.setattr(tests_only_proof, "JUDGE", "later", raising=False)
    assert close() == ""
    assert commits(landing)


@pytest.mark.feature("landed-change-read-once")
def test_a_landing_without_a_green_run_closes_once_the_run_shows_its_tests(landing: dict[str, Any]) -> None:
    log, landing["log"] = landing["log"], ""
    assert "needs a green dev run" in close()
    commits(landing)
    landing["log"] = log
    assert close() == ""
    assert commits(landing) == []


@pytest.mark.feature("landed-change-read-once")
@pytest.mark.parametrize("broken", ["get", "set"])
def test_a_store_that_fails_changes_no_answer(
    landing: dict[str, Any], kept: StoreDouble, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    def refuse(*args: Any, **options: Any) -> None:
        raise StoreError("not permitted")

    monkeypatch.setattr(kept, broken, refuse)
    assert (close(), close()) == ("", "")


@pytest.mark.feature("landed-change-read-once")
def test_a_kept_answer_that_cannot_be_read_is_asked_again(landing: dict[str, Any], kept: StoreDouble) -> None:
    close()
    for key in list(kept.scan_iter(f"{store.PREFIX}:landing-kept:*")):
        kept.set(key, "{")
    commits(landing)
    assert close() == ""
    assert commits(landing)
    assert close() == ""
    assert commits(landing) == []


@pytest.mark.feature("landed-change-read-once")
def test_a_kept_landing_expires(landing: dict[str, Any], kept: StoreDouble) -> None:
    close()
    keys = list(kept.scan_iter(f"{store.PREFIX}:landing-kept:*"))
    assert keys
    assert all(0 < kept.ttl(key) <= tests_only_proof.KEPT_S for key in keys)


@pytest.fixture
def unreleased(landing: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The landing registers a check no release holds yet; ``status`` is how dev compares with it."""
    landing["files"] = [{"filename": "scripts/product.py"}, {"filename": REGISTERED, "status": "added"}]
    landing["status"] = "ahead"

    def rest(path: str, run: Any) -> Any:
        landing["reads"].append(path)
        return {"status": landing["status"]} if "/compare/" in path else {"commit": {"message": "The fix, task t1"}}

    def served(kept_s: float = 0) -> frozenset[str]:
        return frozenset()

    monkeypatch.setattr(merge_queue, "rest", rest)
    monkeypatch.setattr(fresh_proof, "served", served)
    return landing


def waits(kept: StoreDouble) -> str:
    return fresh_proof.require(kept, "sw", {**TASK, fresh_proof.FIELD: CHECK})


@pytest.mark.feature("landed-change-read-once")
def test_a_second_pass_over_a_check_no_release_holds_reads_no_commit(
    unreleased: dict[str, Any], kept: StoreDouble
) -> None:
    first = waits(kept)
    assert first == f"tasks/t1 {fresh_proof.WAITS.format(check=CHECK)}"
    assert commits(unreleased)
    assert waits(kept) == first
    assert commits(unreleased) == []


@pytest.mark.feature("landed-change-read-once")
def test_a_landing_not_on_dev_yet_is_asked_again(unreleased: dict[str, Any], kept: StoreDouble) -> None:
    unreleased["status"] = "diverged"
    assert fresh_proof.NAMELESS in waits(kept)
    unreleased["status"] = "ahead"
    assert waits(kept) == f"tasks/t1 {fresh_proof.WAITS.format(check=CHECK)}"


@pytest.mark.feature("landed-change-read-once")
def test_the_names_a_landing_registered_are_asked_again_after_a_failed_read(
    unreleased: dict[str, Any], kept: StoreDouble
) -> None:
    unreleased["broken"] = f"/commits/{max(OWN)}?"
    with pytest.raises(SwarmError):
        fresh_proof.registered_by(TASK)
    unreleased["broken"] = ""
    assert fresh_proof.registered_by(TASK) == [CHECK]
