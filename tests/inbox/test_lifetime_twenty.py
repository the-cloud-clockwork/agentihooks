"""Runs the renewal test twenty times on records and every share of its file four times; proof branch only."""

from pathlib import Path

import pytest

from tests.inbox.records_backend import hold, shares
from tests.inbox.test_on_records import LEFT_OUT, url  # noqa: F401

FILE = "tests/inbox/test_dispatch.py"


@pytest.mark.timeout(180)
@pytest.mark.parametrize("turn", range(20))
def test_the_renewal(url: str, tmp_path: Path, turn: int) -> None:  # noqa: F811
    hold(url, f"{FILE}::test_renew_by_another_bridge_changes_nothing", tmp_path / "stored")


@pytest.mark.timeout(180)
@pytest.mark.parametrize("turn", range(4))
@pytest.mark.parametrize("share", shares(FILE, 5))
def test_the_file(url: str, tmp_path: Path, share: str, turn: int) -> None:  # noqa: F811
    hold(url, share, tmp_path / "stored", [f"tests/inbox/{test}" for test in LEFT_OUT])
