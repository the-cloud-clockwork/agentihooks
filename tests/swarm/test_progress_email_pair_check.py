"""The fresh session check that only the acting master pair is told to send the progress email."""

from typing import Any

import pytest

from scripts.feature_checks import progress_email_pair
from scripts.swarm import fresh_proof, progress_email
from scripts.swarm_v2 import stand_in

pytestmark = pytest.mark.unit

CHECK = "progress-email-acting-pair"


@pytest.mark.feature("stand-in-status-mail")
def test_the_check_is_registered_and_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS[CHECK] is progress_email_pair.only_the_acting_pair_sends
    assert fresh_proof.CHECKS[CHECK]()
    assert progress_email_pair.main() == 0
    assert "only the acting master pair" in capsys.readouterr().out


@pytest.mark.feature("stand-in-status-mail")
@pytest.mark.parametrize("fault", ["no rule", "front door always", "stand in kept after its close"])
def test_the_check_fails_once_the_rule_is_gone_or_reads_the_wrong_pair(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    def acting(redis: Any, slug: str) -> str:
        opened = fault != "front door always" and stand_in.current(redis, slug).epoch
        return f"master-2@{slug}" if opened else f"master@{slug}"

    if fault == "no rule":
        monkeypatch.setattr(progress_email, "may_send", lambda store: True)
    else:
        monkeypatch.setattr(stand_in, "acting_seat", acting)
    assert not fresh_proof.CHECKS[CHECK]()
    assert progress_email_pair.main() == 1
    assert "FAIL" in capsys.readouterr().out
