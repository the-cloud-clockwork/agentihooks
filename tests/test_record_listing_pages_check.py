"""The live check of the listing in pages fails once a listing reads all its records in one call."""

import pytest

from scripts.feature_checks import record_listing_pages as check
from scripts.inbox import records

pytestmark = pytest.mark.unit


@pytest.mark.feature("record-listing-pages")
def test_the_live_check_passes_on_the_client_as_it_is(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert capsys.readouterr().out == f"{check.HELD}\n"
    assert check.read("below") == check.read("notes") == [records.LISTED, records.LISTED, check.OVER]


@pytest.mark.feature("record-listing-pages")
def test_the_live_check_fails_once_a_listing_reads_all_its_records_in_one_call(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    held = 2 * records.LISTED + check.OVER
    monkeypatch.setattr(records, "LISTED", 10 * held)
    assert check.main() == 1
    assert capsys.readouterr().out == f"{check.LACKS.format(most=held)}\n"
