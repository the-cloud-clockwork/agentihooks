"""A spawn refusal hold lifts when the swarm effort range or the asking hive's release changes."""

from types import SimpleNamespace

import pytest

from scripts.hub import admission
from scripts.swarm import effort_range
from tests.hub.test_admission import REFUSAL, SLUG, _refused_give_back, _released, again
from tests.hub.test_admission import rig as rig


def _beat_release(rig: SimpleNamespace, member: str) -> None:
    from scripts.hive import registry

    registry.beat(rig.store.redis, "hive-a", {"heartbeat_at": 6_000, "version": member})


@pytest.mark.feature("hub-refusal-hold-lifts-on-range-or-release")
@pytest.mark.parametrize("change", ["range", "release"])
def test_a_held_task_is_admitted_once_the_swarm_effort_range_or_hive_release_changes(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    _released(rig, monkeypatch, "2.17.1330", "2.17.1330")
    _refused_give_back(rig)
    assert "held" in rig.admitter.admit(SLUG, again(rig))

    if change == "range":
        rig.store.update(SLUG, effort_min="low")
    else:
        _beat_release(rig, "2.17.1340")

    assert rig.admitter.admit(SLUG, again(rig))["hive"] == "hive-a"


@pytest.mark.feature("hub-refusal-hold-lifts-on-range-or-release")
def test_a_held_task_stays_held_when_the_range_and_release_are_rewritten_unchanged(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _released(rig, monkeypatch, "2.17.1330", "2.17.1330")
    _refused_give_back(rig)

    low, high = effort_range.DEFAULT
    rig.store.update(SLUG, effort_min=low, effort_max=high)
    _beat_release(rig, "2.17.1330")

    assert rig.admitter.admit(SLUG, again(rig)) == {"held": f"{admission.REFUSAL_HELD}: {REFUSAL}"}
