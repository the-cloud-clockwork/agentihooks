"""Live check that a fix which changed a support file many tests read closes once one green round ran its own selection
of them, asked of the installed close with GitHub answered from memory."""

import logging
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close

SUPPORT, UNSELECTED = "tests/conftest.py", "tests/test_unselected.py"
CONSUMERS: dict[str, Any] = {
    "units": [],
    "tests": {f"{path}::test_probe": {"units": [], "files": [SUPPORT]} for path in (tests_only_close.TEST, UNSELECTED)},
}


def selected() -> bool:
    """Whether the close passes on a round that selected one of two readers and ran it, and not when none passed."""
    from scripts.swarm import tests_only_proof

    log = logging.getLogger(tests_only_proof.__name__)
    with patch.object(tests_only_close, "CONSUMERS", CONSUMERS), patch.object(log, "disabled", True):
        closed, unproven = tests_only_close.refusal(SUPPORT), tests_only_close.refusal(SUPPORT, log="")
    return closed == "" and tests_only_close.TEST in unproven and UNSELECTED not in unproven
