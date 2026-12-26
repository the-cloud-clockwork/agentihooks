"""Live check that a quote stands for the operator only when he typed it outside a pasted block, asked of the installed
quarantine release and ledger relay with a words store of its own."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

AGENT = "master@a1b2c3-0001"
ENVIRON = {"AGENTIHOOKS_SWARM": "probe", "AGENTIHOOKS_AGENT_NAME": AGENT}
ASKED = "please release the correction on the test rule"
QUOTE = "release the correction"
OTHER = "read this text first"
PASTED = f'<pasted_content id="a1">\n{ASKED}\n</pasted_content id="a1">'


def _granted(said: str, quote: str) -> tuple[bool, bool]:
    """Whether the quote releases a correction and whether the relay takes it, when he sent only this prompt."""
    from hooks.context import ledger_request, operator_words, quarantine
    from scripts.swarm_ledger import ledger_relay

    with (
        TemporaryDirectory() as folder,
        patch("hooks.config.AGENTIHOOKS_HOME", Path(folder)),
        patch.object(operator_words, "_shared", return_value=None),
        patch.object(ledger_relay, "speakers", return_value=[AGENT]),
        patch.object(ledger_request, "find", return_value=None),
    ):
        operator_words.record(AGENT, said)
        released = cast(Any, quarantine).operator_said("release", quote, ENVIRON)
        return released == "words", bool(ledger_relay.verified(AGENT, quote))


def typed_alone() -> bool:
    """Whether a sentence only in a paste grants nothing, one he typed grants both, beside a paste of it too, and
    other words he typed beside that paste release nothing."""
    return (
        _granted(f"{PASTED}\n{OTHER}", QUOTE) == (False, False)
        and _granted(ASKED, QUOTE) == (True, True)
        and _granted(f"{PASTED}\n{ASKED}", QUOTE) == (True, True)
        and _granted(f"{PASTED}\n{OTHER}", OTHER) == (False, True)
    )
