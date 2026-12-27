"""The fresh session check of the two repaired service loops answers no once an error ends either of them."""

import socket
import threading
from typing import Any

import pytest

from scripts.feature_checks import repaired_loops
from scripts.hive import master_google
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("master-google-accept-survives-errors")
def test_the_registered_check_passes_on_both_loops_as_they_are() -> None:
    assert fresh_proof.CHECKS["service-loops-survive-errors"] is repaired_loops.survives
    assert repaired_loops.survives() is True


@pytest.mark.feature("master-google-accept-survives-errors")
def test_the_check_fails_once_an_error_ends_the_sign_in_holder(monkeypatch: pytest.MonkeyPatch) -> None:
    def unguarded(self: master_google.Holder, server: socket.socket, session: int) -> None:
        while True:
            conn, _ = server.accept()
            threading.Thread(target=self.answer, args=(conn, session), daemon=True).start()

    assert repaired_loops.holder_outlives() is True
    monkeypatch.setattr(master_google.Holder, "serve", unguarded)
    assert repaired_loops.holder_outlives() is False


@pytest.mark.feature("mcp-watcher-survives-errors")
async def test_the_check_fails_once_an_error_ends_the_content_watcher(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.mcp_serving import watch

    async def unguarded(mcp: Any) -> None:
        while True:
            await watch.scheduled_wait(watch.SECONDS)
            await watch.refresh(mcp)

    assert await repaired_loops.watcher_outlives() is True
    monkeypatch.setattr(watch, "_watch", unguarded)
    assert await repaired_loops.watcher_outlives() is False
