import pytest

from tests.ci_lab.fail_once import fail_once


def test_a_planted_test_fails_its_first_lab_attempt_and_passes_the_retry(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> None:
    fail_once(request.node.nodeid, tmp_path_factory.getbasetemp())
