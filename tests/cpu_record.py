"""Record each test's CPU seconds into the JSON file `--cpu-path` names, so queue shards can balance on CPU work.

Loaded with `-p tests.cpu_record`.
"""

import pytest

CPU_DURATIONS = ".test_durations.cpu"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--cpu-path", metavar="PATH", help="write each test's CPU seconds to this JSON file")
