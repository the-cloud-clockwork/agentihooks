import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.hub import reconciler
from scripts.storage.errors import StoreSilent
from tests.hub.test_reconciler import rig as rig

pytestmark = pytest.mark.unit


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_an_unreadable_swarm_does_not_hide_the_readable_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Mock()
    store.slugs.return_value = ["silent", "served"]
    refusal = Mock(side_effect=[StoreSilent("no answer"), ""])
    monkeypatch.setattr(reconciler.restore_parts, "refusal", refusal)
    skipped: dict[str, str] = {}
    assert reconciler.event_slugs(store, skipped) == ["served"]
    assert skipped == {"silent": "swarm unavailable: StoreSilent: no answer"}
    refusal.side_effect = None
    refusal.return_value = ""
    assert reconciler.event_slugs(store) == ["silent", "served"]


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_every_swarm_unreadable_stays_an_outage(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Mock()
    store.slugs.return_value = ["one", "two"]
    monkeypatch.setattr(reconciler.restore_parts, "refusal", Mock(side_effect=StoreSilent("no answer")))
    with pytest.raises(StoreSilent, match="no answer"):
        reconciler.event_slugs(store)


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_a_failed_inventory_stays_an_outage() -> None:
    store = Mock()
    store.slugs.side_effect = StoreSilent("inventory unavailable")
    with pytest.raises(StoreSilent, match="inventory unavailable"):
        reconciler.event_slugs(store)


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_a_restore_refusal_is_a_readable_swarm_that_stays_excluded(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Mock()
    store.slugs.return_value = ["restoring"]
    monkeypatch.setattr(reconciler.restore_parts, "refusal", Mock(return_value="restore in progress"))
    assert reconciler.event_slugs(store) == []


@pytest.mark.feature("hub-skips-unreadable-swarm")
def test_the_reconciler_records_an_unreadable_swarm_and_logs_each_cause_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(rig.store, "slugs", lambda: ["silent", "rig"])
    cause = ["no answer"]

    def refusal(store: object, slug: str) -> str:
        if slug == "silent":
            raise StoreSilent(cause[0])
        return ""

    monkeypatch.setattr(reconciler.restore_parts, "refusal", refusal)
    for _ in range(2):
        rig.react.poll()
        rig.clock.return_value += reconciler.INTERVAL_MS
    assert rig.row["state"] == "open"
    entry = rig.bus.state(reconciler.BUCKET).get(reconciler.SKIPPED)
    assert entry is not None and json.loads(entry.value) == {"silent": 1_000_000}
    assert capsys.readouterr().err.count("swarm silent: swarm unavailable: StoreSilent: no answer") == 1
    cause[0] = "refused"
    rig.react.poll()
    assert capsys.readouterr().err.count("swarm silent: swarm unavailable: StoreSilent: refused") == 1
