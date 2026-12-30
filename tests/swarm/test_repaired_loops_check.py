"""The fresh session check of the repaired service loops answers no once an error ends any of them."""

import socket
import sys
import threading
from collections.abc import Callable
from typing import Any

import pytest

from hooks.memory import spool
from scripts import openbao_kv
from scripts.ci_lab import memory_sink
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


@pytest.mark.feature("master-google-holder-terminal-silence")
def test_the_check_refuses_holder_diagnostics_that_reach_the_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    def noisy(event: str, error: Exception) -> None:
        print(type(error).__name__, file=sys.stderr)

    monkeypatch.setattr(master_google, "_log", noisy)
    assert repaired_loops.holder_outlives() is False
    assert repaired_loops.owners_outlive() is False


def _raises_upload(kept: spool.Spool, upload: Callable[[spool.Entry], None]) -> None:
    kept.flush(upload)


def _raises_post(self: Any) -> None:
    self._post_waiting()


def _raises_renewal(self: Any) -> None:
    openbao_kv.renew_self(self._bao)


@pytest.mark.feature("memory-upload-survives-errors")
@pytest.mark.parametrize(
    ("owner", "name", "unguarded"),
    [
        (spool, "_flush_turn", _raises_upload),
        (memory_sink.MemorySink, "flush", _raises_post),
        (master_google.Holder, "renew", _raises_renewal),
    ],
    ids=["memory upload", "lab metrics upload", "sign in renewal"],
)
def test_the_check_fails_once_an_error_ends_an_interval_nobody_asks(
    monkeypatch: pytest.MonkeyPatch, owner: object, name: str, unguarded: Callable[..., None]
) -> None:
    assert repaired_loops.owners_outlive() is True
    monkeypatch.setattr(repaired_loops, "SECONDS", 6)
    monkeypatch.setattr(owner, name, unguarded)
    assert repaired_loops.owners_outlive() is False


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
