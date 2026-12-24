from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import recovery_view as rv
from tests.swarm_ledger import test_swarm_layout as layout
from tests.swarm_ledger.test_swarm_layout import status

browser = layout.browser
open_page = layout.open_page

SEAT = "eng-3@rig"


def card(**changes):
    material = {
        "execution_id": "exe-3",
        "generation": 1,
        "agent": "eng-7",
        "seat": SEAT,
        "task": "pb10",
        "reason": "node_lost",
        "fenced_at_ms": layout.NOW_MS - 120_000,
        "archive_watermark": 4096,
        "tail": "tail after 4096 is lost",
        "checkpoint": {"checkpoint_id": "ckpt-context-1", "sequence": 1, "continuation": "context"},
        "refused": [{"checkpoint_id": "ckpt-native-2", "sequence": 2, "diagnosis": "corrupt_object"}],
        "choices": {"native": "no complete compatible native checkpoint to resume from", "context": "", "fresh": ""},
        "decision": {"mode": rv.PENDING, "replacement": ""},
        "decided_at_ms": 0,
        "requested": "",
        "refused_request": None,
    }
    return rv.pod_card({**material, **changes}, layout.NOW_MS)


def payload(*cards):
    handoffs = [
        {"seat": SEAT, "at": 0, "reason": "", "continuity": "", "binding": "awaiting decision", "successor": "eng-7"}
        | {"awaiting": "eng-7"}
    ]
    return status(recovery={"cards": list(cards), rv.METRIC: {}}, handoffs=handoffs)


@pytest.mark.feature("ledger-restore-choice")
@pytest.mark.browser
def test_a_seat_with_a_recovery_card_decides_from_its_handoff_row(open_page: Callable[..., Any]) -> None:
    page = open_page(payload(card()))
    assert page.tab.locator("#swarm-handoffs a").count() == 0
    assert page.tab.locator("#swarm-handoffs button").all_inner_texts() == ["resume", "fresh"]
    page.tab.locator("#swarm-handoffs button", has_text="resume").click()
    page.tab.wait_for_function("() => !document.querySelector('#swarm-modes button').disabled")
    assert page.puts == [{"action": "restore-decision", "agent": "eng-7", "choice": "resume"}]


@pytest.mark.browser
def test_a_recovery_card_adds_no_panel_or_recovery_choice_button(open_page: Callable[..., Any]) -> None:
    page = open_page(payload(card()))
    assert page.tab.locator("#recovery-box, #swarm-recovery").count() == 0
    assert page.table("swarm-handoffs")[0][4].lower() == "awaiting decision"


@pytest.mark.browser
def test_an_accepted_or_requested_decision_replaces_the_handoff_choices(open_page: Callable[..., Any]) -> None:
    decision = {"mode": "context", "replacement": "exe-4"}
    page = open_page(payload(card(decision=decision, decided_at_ms=layout.NOW_MS)))
    assert page.tab.locator("#swarm-handoffs button").count() == 0
    assert "ACCEPTED: CONTEXT CONTINUATION" in page.text("#swarm-handoffs")
    assert "exe-4" in page.text("#swarm-handoffs")
    page = open_page(payload(card(requested="fresh")))
    assert page.tab.locator("#swarm-handoffs button").count() == 0
    assert "REQUESTED: FRESH START" in page.text("#swarm-handoffs")


@pytest.mark.browser
def test_rollback_without_recovery_material_leaves_the_seat_waiting_with_its_handoff_choices(open_page):
    page = open_page(payload())
    assert page.table("swarm-handoffs")[0][4].lower() == "awaiting decision"
    assert page.tab.locator("#swarm-handoffs button").all_inner_texts() == ["resume", "fresh"]
    page.tab.locator("#swarm-handoffs button", has_text="fresh").click()
    page.tab.wait_for_function("() => !document.querySelector('#swarm-modes button').disabled")
    assert page.puts == [{"action": "restore-decision", "agent": "eng-7", "choice": "fresh"}]
