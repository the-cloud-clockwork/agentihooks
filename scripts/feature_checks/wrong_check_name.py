"""Live check that a fix naming a check registered nowhere is told so and alerted, while one whose check dev has and
this build lacks waits without an alert, asked of the installed rule and ledger over one task held in memory."""

from typing import Any
from unittest.mock import patch

from scripts.feature_checks import short_check_refusal

NEWER, WRONG = "made-by-a-newer-build", "registered-nowhere"


def holds() -> bool:
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import SwarmError

    def read(path: str) -> Any:
        if NEWER.replace("-", "_") in path:
            return {"type": "file"}
        raise SwarmError("gh: Not Found (HTTP 404)")

    with (
        patch.object(fresh_proof, "served", return_value=frozenset()),
        patch.dict(fresh_proof.ON_DEV, clear=True),
        patch.object(fresh_proof, "_read", side_effect=read),
    ):
        newer, wrong = (short_check_refusal.refusal(name) for name in (NEWER, WRONG))
    return (
        all(fresh_proof.NAMELESS in text and len(text) < short_check_refusal.LONGEST for text in (newer, wrong))
        and (fresh_proof.LISTING in newer, fresh_proof.LISTING in wrong) == (False, True)
        and (short_check_refusal.alerts(newer), short_check_refusal.alerts(wrong)) == (0, 1)
    )
