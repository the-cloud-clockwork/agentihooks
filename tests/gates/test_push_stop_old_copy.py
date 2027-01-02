from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from tests.gates.test_push_stop import BRANCH, ME, NOW, git, rig, wait_on

__all__ = ["rig"]
FEATURE = "push-stop-old-copy"
RUN = "https://github.com/o/r/actions/runs/123"


def copies(rig: Any) -> Path:
    head = rig.commit()
    git(rig.seed, "checkout", "-b", "base-moved", "origin/dev")
    (rig.seed / "advance").write_text("advance")
    git(rig.seed, "add", "advance")
    git(rig.seed, "commit", "-m", "advance")
    newer = rig.tree.with_name(f"{BRANCH}-2")
    git(rig.seed, "worktree", "add", "-b", newer.name, str(newer), "HEAD")
    git(newer, "cherry-pick", head)
    git(newer, "push", "origin", f"HEAD:refs/heads/{newer.name}")
    rig.ledger.events.append({"by": ME, "at": NOW + 1000, "kind": "comment added"})
    assert git(newer, "rev-parse", "HEAD") != head
    return newer


@pytest.mark.feature("push-stop-old-copy")
def test_equivalent_old_copy_skips_gate_and_publication(rig: Any) -> None:
    copies(rig)
    with patch.object(rig.gate, "held", return_value="old gate refused") as gate:
        with patch("scripts.gates.push_stop.push", return_value=False) as publication:
            assert rig.stop().allowed
    gate.assert_not_called()
    publication.assert_not_called()
    assert rig.remote_head() == ""


@pytest.mark.feature("push-stop-old-copy")
def test_unique_old_commit_still_holds_stop_and_names_path(rig: Any) -> None:
    copies(rig)
    rig.commit("unique")
    with patch.object(rig.gate, "held", return_value=f"refused in {rig.tree}"):
        result = rig.stop()
    assert not result.allowed
    assert str(rig.tree) in result.reason
    assert rig.remote_head() == ""


@pytest.mark.feature("push-stop-old-copy")
def test_dirty_old_copy_still_holds_stop(rig: Any) -> None:
    copies(rig)
    (rig.tree / "dirty").write_text("unpublished")
    with patch.object(rig.gate, "held", return_value=f"refused in {rig.tree}"):
        assert not rig.stop().allowed


def run_wait(rig: Any) -> dict[str, Any]:
    head = rig.commit()
    git(rig.tree, "push", "origin", f"HEAD:refs/heads/{BRANCH}")
    wait_on(rig, {"kind": "checks", "target": RUN})
    return {"head_sha": head, "status": "in_progress", "repository": {"full_name": "o/r"}}


@pytest.mark.feature("push-stop-old-copy")
def test_recorded_run_wait_for_pushed_head_allows_stop(rig: Any) -> None:
    metadata = run_wait(rig)
    with patch("scripts.gates.push_stop.run_metadata", return_value=metadata, create=True) as reader:
        result = rig.stop()
    assert result.allowed
    assert RUN in result.reason
    assert reader.call_args.args[0] == "repos/o/r/actions/runs/123"
    assert 0 < reader.call_args.args[1] < 10


@pytest.mark.feature("push-stop-old-copy")
@pytest.mark.parametrize("change", ["head", "repository", "completed", "ended", "unavailable"])
def test_run_wait_cannot_hide_unrelated_or_finished_work(rig: Any, change: str) -> None:
    from scripts.swarm.run_wait import Unreachable

    metadata = run_wait(rig)
    if change == "head":
        metadata["head_sha"] = "0" * 40
    elif change == "repository":
        metadata["repository"] = {"full_name": "elsewhere/repo"}
    elif change == "completed":
        metadata["status"] = "completed"
    elif change == "ended":
        wait_on(rig, {"kind": "checks", "target": RUN}, at=NOW - 1000, until=NOW)
    with patch("scripts.gates.push_stop.run_metadata", return_value=metadata, create=True) as reader:
        if change == "unavailable":
            reader.side_effect = Unreachable("unavailable")
        assert not rig.stop().allowed


@pytest.mark.feature("push-stop-old-copy")
def test_run_read_never_spends_the_stop_reserve(rig: Any) -> None:
    metadata = run_wait(rig)
    with patch.object(rig.gate, "left", return_value=0.5):
        with patch("scripts.gates.push_stop.run_metadata", return_value=metadata) as reader:
            assert not rig.stop().allowed
    reader.assert_not_called()


@pytest.mark.feature("push-stop-old-copy")
def test_an_unpushed_newer_copy_does_not_cover_old_work(rig: Any) -> None:
    newer = copies(rig)
    (newer / "later").write_text("later")
    git(newer, "add", "later")
    git(newer, "commit", "-m", "later")
    with patch.object(rig.gate, "held", return_value=f"refused in {rig.tree}"):
        result = rig.stop()
    assert not result.allowed
    assert str(rig.tree) in result.reason


@pytest.mark.feature("push-stop-old-copy")
def test_an_unreadable_wait_does_not_hide_unrecorded_progress(rig: Any) -> None:
    run_wait(rig)
    with patch("scripts.swarm.idle.wait", side_effect=[TypeError("unreadable"), None]):
        assert not rig.stop().allowed
