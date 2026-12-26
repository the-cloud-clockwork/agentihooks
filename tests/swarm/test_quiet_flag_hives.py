"""The live check of the quiet flag answers no once the flag stays on the tick's machine or a rewritten copy hides it."""

from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import quiet_flag_hives
from scripts.gates import quiet
from scripts.hive import reports
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("quiet-flag-reaches-hives")
@pytest.mark.parametrize(
    ("owner", "name", "wrong"),
    [(quiet, "deliver", lambda *given: None), (reports, "workspace_host", lambda agent: "")],
)
def test_the_quiet_flag_check_fails_once_a_flag_stays_behind_or_a_copy_hides_the_agent(
    owner: Any, name: str, wrong: Any
) -> None:
    assert fresh_proof.CHECKS["quiet-flag-over-hives"] is quiet_flag_hives.reached
    assert quiet_flag_hives.reached()
    with patch.object(owner, name, wrong):
        assert not quiet_flag_hives.reached()


@pytest.mark.feature("quiet-flag-reaches-hives")
def test_the_quiet_flag_check_fails_once_an_old_copy_still_refuses() -> None:
    with patch.object(quiet, "COPY_LASTS_MS", 60 * 60_000):
        assert not quiet_flag_hives.reached()


@pytest.mark.feature("quiet-records-outlive-roll")
def test_the_quiet_record_check_fails_once_the_line_stays_in_the_home_of_the_old_controller() -> None:
    assert fresh_proof.CHECKS["quiet-records-outlive-roll"] is quiet_flag_hives.outlived
    assert quiet_flag_hives.outlived()
    with patch.object(quiet, "_keep", lambda *given: None):
        assert not quiet_flag_hives.outlived()
