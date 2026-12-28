"""The fresh session check that a changed profile home reaches only its own sessions of the shared tool server."""

from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.mcp import _library, _session
from hooks.mcp._library import Library
from scripts.feature_checks import mcp_home_change
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.fixture(autouse=True)
def own_process(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.mcp_serving import watch

    monkeypatch.setattr(watch, "LIBRARY", Library())
    monkeypatch.setattr(_session, "_ENV_FALLBACK_ALLOWED", True)
    monkeypatch.delenv(_session.TARGET, raising=False)
    for name in _library.OWN_HOME.values():
        monkeypatch.setenv(name, "")


@pytest.mark.feature("mcp-home-change-own-sessions")
def test_the_registered_check_holds_on_the_server_as_it_is(tmp_path: Path) -> None:
    assert fresh_proof.CHECKS["mcp-server-home-change"] is mcp_home_change.read
    assert mcp_home_change.read() is True
    assert mcp_home_change.probe(tmp_path) is True


def _every_listener(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.server.subscriptions import InMemorySubscriptionBus

    from scripts.mcp_serving import watch

    monkeypatch.setattr(watch, "HomeBus", InMemorySubscriptionBus)


def _kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_library, "THROWAWAY", "another key")


@pytest.mark.feature("mcp-home-change-own-sessions")
@pytest.mark.parametrize("broken", [_every_listener, _kept])
def test_the_check_fails_once_all_sessions_hear_of_it_or_a_throwaway_home_is_kept(
    broken: Callable[[pytest.MonkeyPatch], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken(monkeypatch)
    assert mcp_home_change.probe(tmp_path) is False
