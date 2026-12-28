"""Live check that a documentation task takes the commit its source task closed with out of a proof that also holds text,
and no other commit that text mentions. Played over made up links with every GitHub read answered here."""

from typing import Any
from unittest.mock import patch

COMMIT = "https://github.com/probe/probe/commit/"
PULL = "https://github.com/probe/probe/pull/1"
OWN, OTHER, OFF_DEV = (COMMIT + digit * 40 for digit in "abc")
MESSAGES = {OWN: "Repair the probe; task t1", OTHER: "Bring the defect; task t2", OFF_DEV: ""}


def beside_text() -> bool:
    """Whether the source's own commit on dev is read out of its text, and no commit where the text names none of its own."""
    from hooks.context import documentation_evidence
    from scripts.swarm import ledger_events

    source: dict[str, Any] = {"id": "t1", "kind": "code", "pr_url": PULL}
    texts = (f"Red at {OFF_DEV}, the defect came with {OTHER}", "The tests are green")
    proofs = (f"{texts[0]} {OWN}", *texts)
    with patch.object(ledger_events, "landed", MESSAGES.__getitem__):
        found = [documentation_evidence.delivered_commits({**source, "proof": {"evidence": proof}}) for proof in proofs]
    return found == [[OWN], [], []]
