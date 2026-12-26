"""A compaction lets go of the seat cron texts of the session itself, and a store that fails stops no compaction."""

import sys

import pytest

from hooks.context import cron_texts, inbox_delivery
from scripts.storage.errors import StoreSilent

pytestmark = pytest.mark.unit


@pytest.fixture
def forgotten(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    sessions: list[str] = []
    monkeypatch.setattr(inbox_delivery, "forget_cron_texts", sessions.append)
    return sessions


@pytest.mark.feature("seat-cron-text-once")
def test_only_the_compaction_of_the_session_itself_lets_go_of_its_texts(forgotten: list[str]) -> None:
    cron_texts.compacted({"session_id": "s1", "agent_id": "helper"})
    assert forgotten == []
    cron_texts.compacted({"session_id": "s1"})
    assert forgotten == ["s1"]


@pytest.mark.feature("seat-cron-text-once")
def test_windows_loads_no_inbox_for_it(forgotten: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    cron_texts.compacted({"session_id": "s1"})
    assert forgotten == []


@pytest.mark.feature("seat-cron-text-once")
def test_a_store_that_fails_is_logged_and_the_compaction_goes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[str] = []

    def silent(session_id: str) -> None:
        raise StoreSilent("no answer")

    def note(message: str, payload: dict[str, str]) -> None:
        logged.append(payload["error"])

    monkeypatch.setattr(inbox_delivery, "forget_cron_texts", silent)
    monkeypatch.setattr(cron_texts, "log", note)
    cron_texts.compacted({"session_id": "s1"})
    assert logged == ["no answer"]
