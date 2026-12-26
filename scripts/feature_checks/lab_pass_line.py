"""Live check that the line of a slow CI lab scheduler pass adds up, asked of the installed step times."""

from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from scripts.ci_lab import pass_times

LINE = "pass took 40.0 s: release 25.0 s in 1, start 10.0 s in 1; 15.0 s in no step\n"


def adds_up() -> bool:
    """Whether the line ends with the seconds outside every step, a step inside another one counted once."""
    now = 0.0
    printed = StringIO()
    with patch.object(pass_times, "clock", lambda: now), redirect_stdout(printed), pass_times.reported():
        with pass_times.part("release"):
            now += 5.0
            with pass_times.part("start"):
                now += 10.0
            now += 10.0
        now += 15.0
    return printed.getvalue() == LINE
