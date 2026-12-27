import os
from pathlib import Path
from typing import Any

import pytest

from hooks.context import broadcast, inbox_delivery
from scripts.inbox.store import InboxStore
from scripts.swarm import master_critical, naming
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_alerts
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit
FEATURE = "critical-notice-through-inbox"
SESSION = "critical-notice-session"
RECEIVER = "critical-notice-canary"


class ScratchLedger:
    def __init__(self, inbox: InboxStore) -> None:
        self.inbox = inbox
        self.doc: dict[str, Any] = {"alerts": []}

    def alerts(self, slug: str) -> list[dict[str, Any]]:
        return self.doc["alerts"]

    def raise_alert(self, slug: str, source: str, text: str) -> None:
        row = ledger_alerts.alert_row(self.doc, 1, 0, source, text, "master")
        ledger_alerts.deliver(self.inbox, slug, [row], 1, RECEIVER)


@pytest.fixture
def critical_notice(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[InboxStore, str, str]:
    monkeypatch.setattr(broadcast, "_broadcast_path", lambda: tmp_path / "broadcasts.json")
    monkeypatch.setattr(broadcast, "_sessions_path", lambda: tmp_path / "sessions.json")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", RECEIVER)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    double = StoreDouble()
    inbox, store = InboxStore(double), RedisStore(double)
    monkeypatch.setattr(inbox_delivery, "connect", lambda env: inbox)
    slug = naming.proof_slug(
        {"AGENTIHOOKS_AGENT_NAME": "engineer@323133-30068", "AGENTIHOOKS_SWARM_TASK": "t-hook-broadcast-text-out"}
    )
    store.create(SwarmConfig(slug, str(tmp_path), max_eng=0, max_ci=0, scratch=True))
    store.update(slug, state="running")
    broadcast.register_session(SESSION, os.getpid(), str(tmp_path), "canary", name=RECEIVER)
    assert store.config(slug).scratch
    assert master_critical.bound(store, slug, set()) == ""
    ledger = ScratchLedger(inbox)
    env = {master_critical.MINUTES: "1"}
    master_critical.watch(store, ledger, slug, set(), 1_000, env, lambda slug, at: 1)
    master_critical.watch(store, ledger, slug, set(), 61_000, env, lambda slug, at: 1)
    return inbox, slug, master_critical.CRITICAL.format(slug=slug, minutes=1)


@pytest.mark.feature("critical-notice-through-inbox")
def test_scratch_empty_master_notice_arrives_in_a_registered_sessions_inbox(
    critical_notice: tuple[InboxStore, str, str],
) -> None:
    inbox, slug, text = critical_notice
    context = inbox_delivery.pending_context(SESSION, {"AGENTIHOOKS_AGENT_NAME": RECEIVER})
    assert text in context
    assert f"On ledger {slug}:" in context
    messages = inbox.inbox(RECEIVER)
    assert len(messages) == 1
    assert messages[0].state == "delivered"
    assert broadcast.session_name(SESSION) == RECEIVER


@pytest.mark.feature("critical-notice-through-inbox")
def test_the_critical_notice_has_no_separate_broadcast(
    critical_notice: tuple[InboxStore, str, str],
) -> None:
    assert broadcast.list_broadcasts() == []
