"""Live check that swarm done closes a judged refuted cause and names the judge to ask for an unjudged one, asked of the
installed close command over one task held in memory."""

from argparse import Namespace
from types import SimpleNamespace
from typing import Any

SLUG, LINK = "probe", "https://github.com/o/r/issues/7"


def asked() -> bool:
    """Whether a refuted close passes on a slave's judgement, and without one names the message to the front door master
    seat and the wait on its reply; a commit beside it is refused."""
    from scripts.swarm import naming

    judged = [{"id": "c1", "by": naming.build("slave", "abcdef", 2), "at": 1, "text": f"Cause refuted: {LINK}"}]
    unjudged = _refusal([])
    named = f"agentihooks msg send master@{SLUG} " in unjudged and f"swarm {SLUG} wait --on reply" in unjudged
    return named and _refusal(judged) == "" and "lands nothing" in _refusal(judged, "a commit")


def _refusal(thread: list[dict[str, Any]], commit: str = "") -> str:
    """Why the close of a refuted task with this comment thread is refused, empty when it may close."""
    from scripts.swarm import done_gate, naming
    from scripts.swarm.store import SwarmError

    def thread_entries(*_: str) -> list[dict[str, Any]]:
        return thread

    task = {
        "id": "probe",
        "kind": "troubleshoot",
        "state": "claimed",
        "claimed_by": naming.build("engineer", "abcdef", 1),
    }
    args = Namespace(slug=SLUG, pr="", commit=commit)
    try:
        done_gate.proven(SimpleNamespace(thread_entries=thread_entries), args, task, {"refuted": "x", "evidence": LINK})
    except SwarmError as refused:
        return str(refused)
    return ""
