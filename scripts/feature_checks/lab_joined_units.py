"""Live check that the CI lab joins small test files into one unit, asked of the installed unit planner."""

from scripts.ci_lab import expand_tests

SECONDS = {"tests/test_a.py::test_one": 20.0, "tests/test_b.py::test_one": 40.0, "tests/test_c.py::test_one": 5.0}


def joined() -> bool:
    """Whether the files that fit the seconds of one unit share it, the next file starts another one, and files
    without any recorded time stay apart."""
    manifest = {"tests": dict.fromkeys(SECONDS)}
    first, second, third = SECONDS

    def planned(durations: dict[str, float]) -> list[tuple[str, ...]]:
        cut = expand_tests.batches(manifest, durations, expand_tests.BATCH_SECONDS)
        return expand_tests.joined(cut, durations, expand_tests.BATCH_SECONDS)

    return planned(SECONDS) == [(first, second), (third,)] and planned({}) == [(first,), (second,), (third,)]
