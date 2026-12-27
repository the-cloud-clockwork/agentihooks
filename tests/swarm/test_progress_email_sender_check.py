"""The fresh session check that a sent progress email keeps its sender and that the failover grader reads it."""

from typing import Any

import pytest

from scripts.feature_checks import progress_email_sender
from scripts.packaging import failover_evidence
from scripts.swarm import fresh_proof, progress_email

pytestmark = pytest.mark.unit

CHECK = "status-mail-keeps-sender"


@pytest.mark.feature("status-mail-keeps-sender")
def test_the_check_is_registered_and_passes(capsys: pytest.CaptureFixture[str]) -> None:
    assert fresh_proof.CHECKS[CHECK] is progress_email_sender.kept
    assert fresh_proof.CHECKS[CHECK]()
    assert progress_email_sender.main() == 0
    assert "keeps who sent it" in capsys.readouterr().out


@pytest.mark.feature("status-mail-keeps-sender")
@pytest.mark.parametrize("fault", ["name not kept", "name not read"])
def test_the_check_fails_once_the_name_is_dropped_or_the_grader_infers_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    if fault == "name not kept":
        monkeypatch.setattr(progress_email, "sent_by", lambda record: None)
    else:
        grade = failover_evidence.grade

        def inferred(record: dict[str, Any]) -> dict[str, Any]:
            for reading in (*record["during"], record["after"]):
                reading["mail"].pop("sender", None)
            return grade(record)

        monkeypatch.setattr(failover_evidence, "grade", inferred)
    assert not fresh_proof.CHECKS[CHECK]()
    assert progress_email_sender.main() == 1
    assert "FAIL" in capsys.readouterr().out
