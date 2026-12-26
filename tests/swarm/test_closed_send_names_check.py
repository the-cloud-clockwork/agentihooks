"""The fresh session check that a closed inbox message leaves no send name and keeps its receipt name."""

from typing import Any

import pytest

from scripts.feature_checks import closed_send_names
from scripts.hub.inbox_wake import InboxWake
from scripts.inbox.bus import SeatConsumer, SeatInbox
from scripts.inbox.store import InboxStore
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "closed-message-leaves-no-send-name"


@pytest.mark.feature("inbox-send-name-ends")
def test_the_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS[CHECK] is closed_send_names.ended
    assert closed_send_names.ended() is True


@pytest.mark.feature("inbox-send-name-ends")
@pytest.mark.parametrize("fault", ["no-note", "note-kept", "name-kept", "open-name-goes", "receipt-goes"])
def test_the_check_fails_once_the_repair_is_undone(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    forget = SeatInbox.forget_send

    def both(mail: Any, item_id: str) -> None:
        forget(mail, item_id)
        receipt = SeatConsumer(mail.bus, mail.state, mail.swarm, closed_send_names.SEAT, "probe")._key(item_id)
        mail.state.delete(receipt, mail.state.get(receipt).revision)

    def nothing(*_: Any) -> None:
        return None

    def stage_end_only(store: Any, pipe: Any, item_id: str, address: str) -> None:
        pipe.expire(item_id, 1)

    faults: dict[str, tuple[Any, str, Any]] = {
        "no-note": (InboxStore, "note_closed", nothing),
        "note-kept": (InboxStore, "stage_keep", stage_end_only),
        "name-kept": (SeatInbox, "forget_send", nothing),
        "open-name-goes": (InboxWake, "_open", lambda *_: False),
        "receipt-goes": (SeatInbox, "forget_send", both),
    }
    monkeypatch.setattr(*faults[fault])
    assert fresh_proof.CHECKS[CHECK]() is False
