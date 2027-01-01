import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from scripts.hive import registry
from scripts.swarm import status, swarm_priority
from tests.hub.test_admission import SLUG, rig
from tests.hub.test_admission_lane_cap import agent
from tests.hub.test_handoff_ranking import ranker
from tests.hub.test_unplaceable_kept_place import fleet

pytestmark = pytest.mark.feature("status-names-unplaceable-order")
_fixtures = rig


@pytest.mark.parametrize("producer", ["hub", "tick"])
@pytest.mark.feature("status-names-unplaceable-order")
def test_closed_only_machine_is_named_once_without_another_hive_scan(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, producer: str
) -> None:
    fleet(rig, monkeypatch, hive="closed-machine")
    rig.found["tasks"][0]["title"] = "Ordered repair"
    with patch.object(registry, "hives", wraps=registry.hives) as scanned:
        if producer == "hub":
            ranker(rig).poll()
        else:
            swarm_priority.refresh(rig.store, rig.admitter.source.snapshot(SLUG), 7_000)
        scans = scanned.call_count
        shown = swarm_priority.placement_status(rig.store, SLUG, 7_000)
        with patch.object(status, "now_ms", return_value=7_000):
            findings = status.ordered_placement_findings(rig.store, SLUG)
            report = status.status_report(rig.store, SLUG, rig.found, found=[])
            assert report["ordered_placement"] == shown
        assert scanned.call_count == scans
    assert shown["state"] == "fresh"
    assert [row["task"] for row in shown["tasks"]] == ["t1"]
    assert shown["tasks"][0]["title"] == "Ordered repair"
    assert "No live machine" in shown["tasks"][0]["reason"]
    assert len(findings) == 1
    assert findings[0].subject == "t1"
    assert "Ordered repair" in findings[0].summary
    assert findings[0].measure == 1
    saved = json.loads(rig.store.redis.get(rig.store.key(SLUG, swarm_priority.READY)))
    assert saved["tasks"] == []


@pytest.mark.feature("status-names-unplaceable-order")
def test_allowed_machine_without_a_free_place_has_no_impossible_task(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet(rig, monkeypatch)
    for name in ("a", "b"):
        agent(rig, "eng", name)
    ranker(rig).poll()
    assert swarm_priority.placement_status(rig.store, SLUG, 7_000)["tasks"] == []
    with patch.object(status, "now_ms", return_value=7_000):
        assert status.ordered_placement_findings(rig.store, SLUG) == []


@pytest.mark.feature("status-names-unplaceable-order")
def test_opening_the_allowed_machine_clears_the_saved_rejection(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet(rig, monkeypatch, hive="closed-machine")
    ranker(rig).poll()
    registry.beat(rig.store.redis, "closed-machine", {"heartbeat_at": 6_000})
    registry.update(rig.store.redis, "closed-machine", ["excluded=master"])
    swarm_priority.refresh(rig.store, rig.admitter.source.snapshot(SLUG), 7_000)
    assert swarm_priority.placement_status(rig.store, SLUG, 7_000)["tasks"] == []


@pytest.mark.parametrize("raw, expected", [(None, "absent"), ('{"at": 0, "tasks": [], "unplaceable": []}', "old")])
@pytest.mark.feature("status-names-unplaceable-order")
def test_missing_or_old_answer_says_so_and_raises_no_finding(
    rig: SimpleNamespace, raw: str | None, expected: str
) -> None:
    if raw is not None:
        rig.store.redis.set(rig.store.key(SLUG, swarm_priority.READY), raw)
    at = swarm_priority.FRESH_MS + 1
    assert swarm_priority.placement_status(rig.store, SLUG, at) == {"state": expected, "tasks": []}
    with patch.object(status, "now_ms", return_value=at):
        assert status.ordered_placement_findings(rig.store, SLUG) == []


@pytest.mark.feature("status-names-unplaceable-order")
def test_the_session_check_detects_lost_status_visibility(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fresh_proof

    check = fresh_proof.CHECKS["status-names-unplaceable-order"]
    assert check() is True
    monkeypatch.setattr(status, "ordered_placement_findings", lambda *_: [])
    assert check() is False


@pytest.mark.parametrize("focused", [True, False])
@pytest.mark.feature("status-names-unplaceable-order")
def test_impossible_order_remains_visible_without_a_free_lane_or_focus(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, focused: bool
) -> None:
    fleet(rig, monkeypatch, hive="closed-machine")
    for name in ("a", "b"):
        agent(rig, "eng", name)
    if not focused:
        rig.found["freezes"] = []
    swarm_priority.refresh(rig.store, rig.admitter.source.snapshot(SLUG), 7_000)
    assert [row["task"] for row in swarm_priority.placement_status(rig.store, SLUG, 7_000)["tasks"]] == ["t1"]


@pytest.mark.feature("status-names-unplaceable-order")
def test_each_impossible_order_counts_once_and_ordinary_work_stays_silent(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet(rig, monkeypatch, hive="closed-machine")
    second = {**rig.found["tasks"][0], "id": "second", "title": "Second order"}
    rig.found["tasks"].append(second)
    rig.rows["second"] = second
    rig.found["tasks"][-2]["hive"] = "closed-machine"
    swarm_priority.refresh(rig.store, rig.admitter.source.snapshot(SLUG), 7_000)
    with patch.object(status, "now_ms", return_value=7_000):
        findings = status.ordered_placement_findings(rig.store, SLUG)
    assert {finding.subject for finding in findings} == {"t1", "second"}
    assert len(findings) == 2
    assert all(finding.measure == 1 for finding in findings)
