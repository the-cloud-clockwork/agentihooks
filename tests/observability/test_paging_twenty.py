"""Runs the repeated streamed generations paging test twenty times; lives only on a proof branch."""

from pathlib import Path

import pytest

from tests.observability import test_trace_paging as paging
from tests.observability.test_trace_paging import quiet, tmp_path  # noqa: F401


@pytest.mark.parametrize("turn", range(20))
def test_the_paging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, quiet: None, turn: int) -> None:  # noqa: F811
    paging.test_repeated_streamed_generations_page_without_lost_or_doubled_observations(tmp_path, monkeypatch, quiet)
