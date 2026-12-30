import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.feature_checks import drill_log
from scripts.packaging import failover_drill as drill
from scripts.swarm import fresh_proof

CHECK = "drill-log-checked-before-upload"


@pytest.mark.feature("workstation-failover-independent-drill")
def test_the_registered_check_plays_cleanup_without_touching_live_resources(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pending = [("unrelated", Mock(), tmp_path / "unrelated.log")]
    monkeypatch.setattr(drill, "FOLLOWED", pending)

    def refused(*args: object, **kwargs: object) -> None:
        raise AssertionError("the check must not run Docker")

    monkeypatch.setattr(subprocess, "run", refused)
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK] is drill_log.held_back
    assert fresh_proof.CHECKS[CHECK]() is True
    assert drill.FOLLOWED is pending
    assert len(pending) == 1
    assert drill.subprocess is subprocess
    assert subprocess.run is refused


@pytest.mark.feature("workstation-failover-independent-drill")
@pytest.mark.parametrize("broken", ["raw", "missing", "errors"])
def test_the_registered_check_refuses_raw_missing_or_useless_logs(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    def cleanup() -> None:
        for _, _, kept in drill.FOLLOWED:
            if broken == "missing":
                kept.unlink()
            elif broken == "errors":
                kept.write_text("a clean log without the server error or timing\n")

    monkeypatch.setattr(drill, "finish_logs", cleanup)
    assert fresh_proof.CHECKS[CHECK]() is False
