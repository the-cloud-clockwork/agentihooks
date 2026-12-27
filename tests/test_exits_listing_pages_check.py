"""The live check for the exits sweep's listing in pages passes on the installed sweep and fails on a whole listing."""

import pytest

from scripts.feature_checks import exits_listing_pages as check
from scripts.inbox import seats

pytestmark = pytest.mark.unit


@pytest.mark.feature("exits-listing-pages")
def test_the_check_passes_on_the_installed_listing() -> None:
    assert check.read(3 * check.PAGE) == check.PAGE == 2000
    assert check.line().startswith("PASS: ")
    assert check.main() == 0


@pytest.mark.feature("exits-listing-pages")
def test_the_check_fails_once_a_pass_lists_more_than_a_page(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seats, "EXITS_PAGE", 3 * check.PAGE)
    assert check.line() == check.LACKS.format(most=3 * check.PAGE)
    assert check.main() == 1
