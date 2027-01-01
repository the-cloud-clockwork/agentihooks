"""Live check that the installed CI lab lists a case a test file gained through the file its parameters come from, while
the test file itself stayed the same, asked of its planner over a made up tree."""

import json
from typing import Any

MODULE, SOURCE = "tests/test_values.py", "tests/values.json"
TEST = (
    b"import json\nfrom pathlib import Path\n\nimport pytest\n\n"
    b"VALUES = json.loads(Path(__file__).with_name('values.json').read_text())\n\n\n"
    b"@pytest.mark.parametrize('value', VALUES)\ndef test_value(value):\n    assert value\n"
)
SHARD = "@ci-lab-shard-"


def _cases(source: bytes) -> list[str]:
    return [f"{MODULE}::test_value[{value}]" for value in json.loads(source)]


def _selects(member: str, case: str) -> bool:
    """Whether a unit that names the member runs the case: by its name, by its file, or by its part of the file."""
    from scripts.ci_lab.collection_inputs import partition_of

    path, sharded, part = member.partition(SHARD)
    if not sharded:
        return member in (case, MODULE)
    index, count = map(int, part.split("-"))
    return path == MODULE and partition_of(case, count) == index


def listed() -> bool:
    """Whether the next list runs every current case once, under keys no earlier list held, for a test file that fits
    one unit and for one split over several."""
    from scripts.ci_lab import expand_tests
    from scripts.ci_lab.digests import Toolchain

    former, current = b"[1, 2]", b"[1, 2, 3]"
    record: dict[str, Any] = {"units": [], "files": [], "escapes": False}
    manifest: dict[str, Any] = {"units": [], "tests": dict.fromkeys(_cases(former), record)}
    toolchain = Toolchain("3.12", {}, "lock", "project", "image", {})
    blobs = {MODULE: "same", SOURCE: "old"}
    for seconds in (1.0, expand_tests.BATCH_SECONDS):
        durations = dict.fromkeys(_cases(former), seconds)
        before, after = (
            expand_tests.units(
                manifest, {MODULE: TEST, SOURCE: source}, {**blobs, SOURCE: blob}, durations, toolchain, blobs
            )
            for source, blob in ((former, "old"), (current, "new"))
        )
        for case in _cases(current):
            if sum(_selects(member, case) for unit in after for member in unit.members) != 1:
                return False
        if {unit.key for unit in before} & {unit.key for unit in after}:
            return False
    return True
