from dataclasses import replace
from uuid import uuid4

import pytest

from hooks.connectors import channels
from scripts.feature_checks import connector_channel
from scripts.inbox import channel_send
from scripts.inbox.store import InboxStore
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "connector-channel-reconciled"


@pytest.mark.feature("connector-blocks")
def test_channel_check_passes_and_refuses_removed_reconciliation(monkeypatch: pytest.MonkeyPatch) -> None:
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK] is connector_channel.reconciled
    assert fresh_proof._observe(CHECK) is True
    monkeypatch.setattr(channels, "reconcile", lambda *_args: None)
    assert fresh_proof._observe(CHECK) is False


@pytest.mark.feature("connector-blocks")
def test_channel_check_refuses_an_unchanged_block_sent_again(monkeypatch: pytest.MonkeyPatch) -> None:
    assert CHECK in fresh_proof.CHECKS
    send = channel_send.send

    def duplicate(notice: channel_send.Notice, by: str, store: InboxStore | None) -> channel_send.Reached:
        return send(replace(notice, delivery=uuid4().hex), by, store)

    monkeypatch.setattr(channel_send, "send", duplicate)
    assert fresh_proof._observe(CHECK) is False
