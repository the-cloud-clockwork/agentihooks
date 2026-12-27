"""The live check of the size of a read fails once a read names its records in one request."""

import pytest

from scripts.feature_checks import record_read_names as check
from scripts.inbox import records

pytestmark = pytest.mark.unit


@pytest.mark.feature("record-read-names-few-records")
def test_the_live_check_passes_on_the_client_as_it_is(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert capsys.readouterr().out == f"{check.HELD}\n"
    assert check.named("many") == check.named("at_once") == [8, 8, 8, 6]


@pytest.mark.feature("record-read-names-few-records")
def test_the_live_check_fails_once_a_plain_read_names_all_its_records_in_one_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(records, "NAMED", 500)
    assert check.main() == 1
    assert capsys.readouterr().out == f"{check.LACKS.format(most=30, one=30)}\n"
