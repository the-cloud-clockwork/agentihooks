"""Live check that the push check names a test with a fixed allowance of processor time by file, line and name, and lets
one pass that measures growth between two sizes."""

from contextlib import redirect_stdout
from io import StringIO

from scripts.feature_checks.prepush_wall_clock import TEST, verdict

FIXED = (
    "import time\n\n\ndef test_probe():\n    start = time.process_time()\n    assert time.process_time() - start < 1\n"
)
GROWTH = """import time


def spent(size):
    start = time.process_time()
    sum(range(size))
    return time.process_time() - start


def test_probe():
    assert spent(2000) / spent(1000) < 4
"""


def named() -> bool:
    """Whether the fixed allowance is refused with the way out in its words and the measured growth is not."""
    with redirect_stdout(StringIO()):
        refused, passed = verdict(FIXED), verdict(GROWTH)
    return (
        refused is not None
        and passed is not None
        and refused[0] == 1
        and f"::error::{TEST}:6: test_probe asserts fixed processor time; measure growth" in refused[1]
        and passed[0] == 0
    )
