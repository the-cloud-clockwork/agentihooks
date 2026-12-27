import logging

import pytest

from scripts.feature_checks import command_error_last
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("command-ends-with-its-error")
def test_the_end_of_an_upgraded_connection_prints_nothing_and_other_lines_stay() -> None:
    assert fresh_proof.CHECKS["command-ends-with-its-error"] is command_error_last.only_the_harmless_line_is_dropped
    assert command_error_last.only_the_harmless_line_is_dropped()


@pytest.mark.feature("command-ends-with-its-error")
@pytest.mark.parametrize("kept", [True, False], ids=["prints every line", "prints no line"])
def test_the_check_refuses_a_filter_that_drops_too_little_or_too_much(
    monkeypatch: pytest.MonkeyPatch, kept: bool
) -> None:
    from scripts.events import nats as _nats  # noqa: F401  # pyright: ignore[reportUnusedImport]

    monkeypatch.setattr(logging.getLogger("asyncio"), "filters", [lambda record: kept])
    assert not command_error_last.only_the_harmless_line_is_dropped()
