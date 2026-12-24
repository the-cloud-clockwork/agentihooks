"""Fail a test that needs Chromium and does not carry the browser marker itself, and a marked one that finds no Chromium
in a CI lab unit, which holds the image's browser path, so a wrong path or an old browser is never green. Under a mutant
the marked test keeps its skip, since a failure there would count as a kill."""

import os
import sys
from collections.abc import Generator

import pytest

RULE = "This test needs Chromium: put @pytest.mark.browser on the test itself, so the CI lab never lets it skip."
LAB = "CI_LAB_PORT_FIRST"
SWITCH = "MUTANT_UNDER_TEST"
STATS = "stats"
NO_CHROMIUM = (
    "This lab unit found no Chromium: the image's browser does not match the head's Playwright, or its path is wrong."
)
API = "playwright.sync_api"
MISSING = ("no chromium", "could not import 'playwright")


def holds_browser(item: pytest.Item) -> bool:
    """Whether a fixture the test uses, directly or through another, is an open browser."""
    kind = getattr(sys.modules.get(API), "Browser", None)
    fixtures = getattr(getattr(item, "_fixtureinfo", None), "name2fixturedefs", {})
    if not isinstance(kind, type):
        return False
    return any(
        fixture.cached_result is not None and isinstance(fixture.cached_result[0], kind)
        for found in fixtures.values()
        for fixture in found
    )


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    owners = [node for node, _ in item.iter_markers_with_node("browser")]
    skipped = report.skipped and any(reason in str(report.longrepr) for reason in MISSING)
    if item in owners:
        if skipped and LAB in os.environ and os.environ.get(SWITCH, STATS) == STATS:
            report.outcome = "failed"
            report.longrepr = f"{NO_CHROMIUM}\n{report.longrepr}"
        return report
    if skipped or call.when == "setup" and report.passed and (owners or holds_browser(item)):
        report.outcome = "failed"
        report.longrepr = RULE
    return report
