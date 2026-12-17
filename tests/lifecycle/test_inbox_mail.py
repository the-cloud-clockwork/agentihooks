"""The lifecycle sweep settles the pending mail of sessions this host saw end."""

from pathlib import Path
from typing import Any

import fakeredis
import pytest

from hooks.lifecycle import inbox_mail, run
from hooks.lifecycle.liveness import Snapshot
from scripts.inbox import store as inbox_store
from scripts.inbox.store import InboxStore

ROWS = {"gone-id": {"name": "gone", "status": "closed"}, "live-id": {"name": "builder", "status": "alive"}}


@pytest.fixture
def inbox(monkeypatch: pytest.MonkeyPatch) -> InboxStore:
    store = InboxStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
    monkeypatch.setattr(inbox_store, "connect", lambda environ=None, client=None: store)
    monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **kwargs: ROWS)
    return store


def _snapshot() -> Snapshot:
    return Snapshot(boot_id="boot", uptime=9e9, now=1.0)


@pytest.mark.feature("inbox-session-settle-on-evidence")
def test_the_sweep_reports_then_withdraws_the_mail_of_ended_sessions(inbox: InboxStore, tmp_path: Path) -> None:
    gone, kept = (inbox.send("slave@323133-0145", address, "Order") for address in ("gone", "builder"))
    assert run.sweep([], _snapshot(), tmp_path)["inbox_mail"] == {"pending": [gone.id]}
    assert inbox.get(gone.id).state == "pending"
    assert run.sweep([], _snapshot(), tmp_path, act=True)["inbox_mail"] == {"withdrawn": [gone.id]}
    assert (inbox.get(gone.id).state, inbox.get(kept.id).state) == ("cancelled", "pending")


@pytest.mark.feature("inbox-session-settle-on-evidence")
def test_a_scoped_sweep_leaves_the_mail_alone(inbox: InboxStore, tmp_path: Path) -> None:
    gone = inbox.send("slave@323133-0145", "gone", "Order")
    assert run.sweep([], _snapshot(), tmp_path, scope=str(tmp_path), act=True)["inbox_mail"] == {}
    assert inbox.get(gone.id).state == "pending"


@pytest.mark.feature("inbox-session-settle-on-evidence")
def test_the_sweep_skips_the_mail_while_the_swarm_redis_is_unreachable(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(environ: Any = None, client: Any = None) -> InboxStore:
        raise inbox_store.Unreachable("Redis is unreachable (refused); the inbox refuses to run without it")

    monkeypatch.setattr(inbox_store, "connect", refuse)
    report = inbox_mail.sweep_mail(True)
    assert report == {"skipped": "Redis is unreachable (refused); the inbox refuses to run without it"}
