import pytest

from scripts.feature_checks import login_renewal_kept
from scripts.hive import daemon


@pytest.mark.feature("hive-agents-outlive-service")
@pytest.mark.parametrize("mode, expected", [("process", True), ("mixed", False), ("control-group", False), ("", False)])
def test_renewal_check_requires_the_agent_preserving_unit_policy(
    monkeypatch: pytest.MonkeyPatch, mode: str, expected: bool
) -> None:
    monkeypatch.setattr(daemon, "unit", lambda _binary: f"KillMode={mode}\n" if mode else "")
    assert login_renewal_kept.kept() is expected
