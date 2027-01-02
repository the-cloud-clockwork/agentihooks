"""Live check that a close counts a changed conftest.py as run when a test that loads it passed, though no test that
reads it as text was selected, and still refuses one no passed test loads, asked of the installed close with GitHub
answered from memory."""

import logging
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close

LOADED, ELSEWHERE, DATA = "tests/conftest.py", "tests/elsewhere/conftest.py", "tests/probe.json"
SCANNER = "tests/test_unselected.py"
RECORD: dict[str, Any] = {
    "units": [],
    "tests": {f"{SCANNER}::test_probe": {"units": [], "files": [LOADED, ELSEWHERE, DATA]}},
    "loaded": {tests_only_close.TEST: [LOADED, DATA], SCANNER: [LOADED, ELSEWHERE]},
}


def counted() -> bool:
    """Whether the fixture closes alone and beside a changed test on the run of a test that loads it, and neither
    without a passed test, nor for a fixture of another folder, nor for a data file."""
    from scripts.swarm import tests_only_proof

    log = logging.getLogger(tests_only_proof.__name__)
    with patch.object(tests_only_close, "CONSUMERS", RECORD), patch.object(log, "disabled", True):
        closed = [tests_only_close.refusal(LOADED), tests_only_close.refusal(tests_only_close.TEST, beside=LOADED)]
        refused = [(LOADED, tests_only_close.refusal(LOADED, log=""))]
        refused += [(path, tests_only_close.refusal(path)) for path in (ELSEWHERE, DATA)]
    return closed == ["", ""] and all(path in said for path, said in refused)
