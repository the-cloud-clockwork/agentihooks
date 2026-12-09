import pytest

from scripts.swarm import checkpoint_diff

pytestmark = pytest.mark.unit


def test_an_item_resolved_between_two_checkpoints_appears_as_resolved():
    earlier = {"open": [{"text": "warm writer proof", "owner": "master"}], "decisions": [], "resolved": []}
    later = {"open": [], "resolved": [{"text": "warm writer proof", "evidence": "merged pr 99"}], "decisions": []}
    assert checkpoint_diff.diff(earlier, later)["newly_resolved"] == [
        {"text": "warm writer proof", "evidence": "merged pr 99"}
    ]


def test_an_unchanged_open_item_appears_as_still_open():
    earlier = {"open": [{"text": "rank fix", "owner": "master"}]}
    later = {"open": [{"text": "rank fix", "owner": "master"}]}
    result = checkpoint_diff.diff(earlier, later)
    assert result["unchanged_open"] == [{"text": "rank fix", "owner": "master"}]
    assert result["newly_opened"] == []
    assert result["newly_resolved"] == []
    assert result["changed"] == []


def test_an_item_with_a_new_owner_appears_as_changed():
    earlier = {"open": [{"text": "hive restart", "owner": "master"}]}
    later = {"open": [{"text": "hive restart", "owner": "eng-1"}]}
    assert checkpoint_diff.diff(earlier, later)["changed"] == [
        {"text": "hive restart", "before_owner": "master", "after_owner": "eng-1"}
    ]


def test_a_new_open_item_appears_as_newly_opened():
    later = {"open": [{"text": "rank fix", "owner": "master"}]}
    assert checkpoint_diff.diff(checkpoint_diff.EMPTY, later)["newly_opened"] == [
        {"text": "rank fix", "owner": "master"}
    ]


def test_decisions_added_and_reversed():
    earlier = {"decisions": ["ship it"], "open": []}
    later = {"decisions": ["ship it", "scale to two"], "reversed": ["skip review"], "open": []}
    result = checkpoint_diff.diff(earlier, later)
    assert result["decisions_added"] == ["scale to two"]
    assert result["decisions_reversed"] == ["skip review"]


def test_the_first_checkpoint_diffs_against_the_empty_baseline():
    later = {"open": [{"text": "a", "owner": "master"}], "decisions": ["ship it"], "resolved": []}
    result = checkpoint_diff.diff(checkpoint_diff.EMPTY, later)
    assert result["newly_opened"] == [{"text": "a", "owner": "master"}]
    assert result["decisions_added"] == ["ship it"]
    assert result["newly_resolved"] == []
    assert result["unchanged_open"] == []
