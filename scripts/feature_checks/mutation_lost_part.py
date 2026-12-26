"""Live check that a mutation run that lost one statistics part leaves out the files that part held a test of and only
those, asked of the installed grader over a made up division."""

from pathlib import Path
from tempfile import TemporaryDirectory

DIVIDED = [["tests/test_a.py"], ["tests/test_b.py::test_x[1]"]]


def graded() -> bool:
    from scripts.ci_mutation import lost
    from scripts.ci_mutation.stats import load_parts, lost_parts, write_part

    with TemporaryDirectory() as name:
        folder = Path(name)
        write_part(folder / "part-0.json", "key", (0, 2), [], "split", DIVIDED)
        gone = lost_parts(folder)
        refused = load_parts(folder, "key")[1]
        taken = load_parts(folder, "key", gone)[1]
    left = [lost.reaching(gone, [entry]) for entry in ("tests/test_a.py", "tests/test_b.py")]
    return bool(refused) and not taken and left == [[], [1]]
