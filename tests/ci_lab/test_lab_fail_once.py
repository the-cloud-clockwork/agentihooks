import pytest


def test_a_planted_test_fails_its_first_lab_attempt_and_passes_the_retry(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> None:
    assert request.node.nodeid
    assert tmp_path_factory.getbasetemp().is_dir()
