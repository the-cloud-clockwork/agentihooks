from unittest.mock import patch

import pytest

from scripts import ci_prepush
from scripts.ci_prepush import fresh_checks_proof
from scripts.feature_checks import prepush_fresh_checks
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_the_check_fails_once_no_or_every_push_is_asked_and_no_or_every_landing_is_told() -> None:
    assert prepush_fresh_checks.told()
    for command in ([], ["ask"]):
        with patch.object(ci_prepush, "_fresh_checks_command", return_value=command):
            assert not prepush_fresh_checks.told()
    for said in ({}, {fresh_checks_proof.TEST: "no green run"}):
        with patch.object(fresh_checks_proof, "refusals", return_value=said):
            assert not prepush_fresh_checks.told()
    with patch.object(fresh_checks_proof, "LISTS", (fresh_checks_proof.FRESH,)):
        assert not prepush_fresh_checks.told()


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_the_registered_fresh_checks_check_answers_with_the_landing_notice() -> None:
    assert fresh_proof.CHECKS["prepush-fresh-checks"] is prepush_fresh_checks.told


@pytest.mark.feature("prepush-fresh-checks-proof")
def test_the_check_of_the_refusal_fails_once_no_every_or_an_unanswered_landing_is_refused() -> None:
    assert fresh_proof.CHECKS["prepush-fresh-checks-refused"] is prepush_fresh_checks.refused
    assert prepush_fresh_checks.refused()
    for code in (0, 1, fresh_checks_proof.REFUSED):
        with patch.object(fresh_checks_proof, "main", return_value=code):
            assert not prepush_fresh_checks.refused()
