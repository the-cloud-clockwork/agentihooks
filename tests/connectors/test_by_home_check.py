"""The fresh session check that project rules reach a home by name or by default, and none once switched off."""

from pathlib import Path

import pytest

from hooks import config
from hooks.connectors import brain
from hooks.context import profile_chain
from scripts.feature_checks import connector_by_home
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("connector-off-by-default")
def test_the_registered_check_holds_and_fails_on_each_planted_fault(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def holds() -> bool:
        return fresh_proof._observe("connector-by-home-only")

    monkeypatch.delenv("AGENTIHOOKS_CONNECTORS")
    assert holds() is True
    for said in (connector_by_home.RULE, ""):
        with monkeypatch.context() as planted:
            planted.setattr(connector_by_home, "_said", lambda *_asked, text=said: text)
            assert holds() is False
    with monkeypatch.context() as planted:
        planted.setattr(config, "AGENTIHOOKS_CONNECTORS", "")
        assert holds() is False
    with monkeypatch.context() as planted:
        planted.setattr(brain, "served", lambda _caller: True)
        assert holds() is False
    (tmp_path / "loud").mkdir()
    (tmp_path / "loud" / "profile.yml").write_text("connectors:\n  project-rules: {}\n")
    monkeypatch.setattr(profile_chain, "BUILT_IN_PROFILES", tmp_path)
    assert holds() is False
