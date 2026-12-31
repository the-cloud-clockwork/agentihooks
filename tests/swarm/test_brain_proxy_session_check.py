"""The live check of the brain proxy's sessions answers no once a refused session is served or a name is unknown."""

from pathlib import Path

import pytest

from hooks.connectors import brain
from scripts.feature_checks import brain_proxy_session
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

CHECK = "brain-proxy-refused-session"


@pytest.mark.feature("brain-proxy-session-parity")
def test_the_registered_check_sees_a_refused_session_without_the_brain() -> None:
    assert fresh_proof.CHECKS[CHECK] is brain_proxy_session.kept
    assert brain_proxy_session.kept()


@pytest.mark.feature("seat-sees-one-brain")
def test_the_registered_check_sees_a_bound_session_without_the_other_brain(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["seat-sees-one-brain"] is brain_proxy_session.one_brain
    assert brain_proxy_session.one_brain()

    def never(_name: str, _home: Path, *_kinds: str) -> bool:
        return False

    monkeypatch.setattr("scripts.mcp_serving.visibility.another_brain", never)
    assert not brain_proxy_session.one_brain()


@pytest.mark.feature("brain-proxy-session-parity")
def test_the_registered_check_fails_once_a_refused_session_is_served(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(_name: str, _home: Path, *_kinds: str) -> bool:
        return False

    monkeypatch.setattr("scripts.mcp_serving.visibility.another_brain", never)
    assert not brain_proxy_session.kept()


@pytest.mark.feature("brain-proxy-session-parity")
def test_the_registered_check_fails_once_the_shared_names_are_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    def unchanged(tool: str) -> str:
        return tool

    monkeypatch.setattr(brain, "direct_name", unchanged)
    assert not brain_proxy_session.kept()
