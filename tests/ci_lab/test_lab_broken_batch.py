import os

os._exit(1)


def test_a_planted_test_never_runs() -> None:
    raise AssertionError
