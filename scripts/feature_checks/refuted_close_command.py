"""Live check that the refusal of a refuted close names the judge to ask and that such a close takes no landing, asked
of the installed close command and the ledger's own rule over one task held in memory."""

from argparse import Namespace
from types import SimpleNamespace
from typing import Any

SLUG, LINK = "probe", "https://github.com/o/r/issues/7"


def asked() -> bool:
    """Whether the ledger's refusal of an unjudged close names the message to the front door master seat and the wait on
    its reply, a slave's judgement leaves no refusal, and a commit beside the close is refused."""
    unjudged = _refusal(judged=False)
    named = f"agentihooks msg send master@{SLUG} " in unjudged and f"swarm {SLUG} wait --on reply" in unjudged
    return named and _refusal(judged=True) == "" and _beside("a commit") and not _beside("")


def _task() -> dict[str, Any]:
    from scripts.swarm import naming

    held = {
        "id": "probe",
        "kind": "troubleshoot",
        "state": "claimed",
        "claimed_by": naming.build("engineer", "abcdef", 1),
    }
    return {**held, "proof": {"refuted": "x", "evidence": LINK}}


def _refusal(judged: bool) -> str:
    """What done prints once the ledger judged the close, empty when it may close."""
    from scripts.swarm import done_gate, naming
    from scripts.swarm.store import SwarmError
    from scripts.swarm_ledger import ledger_refuted

    task = _task()
    said = {"id": "c1", "by": naming.build("slave", "abcdef", 2), "at": 1, "text": f"Cause refuted: {LINK}"}
    thread = [said] if judged else []
    _, refused = ledger_refuted.settled({**task, "comments": thread}, {"state": "done", "proof": task["proof"]})
    return str(done_gate.next_step(SwarmError(refused), SLUG, task)) if refused else ""


def _beside(commit: str) -> bool:
    """Whether the close is refused beside this commit."""
    from scripts.swarm import done_gate
    from scripts.swarm.store import SwarmError

    def get(_: str) -> None:
        return None

    store = SimpleNamespace(redis=SimpleNamespace(get=get))
    try:
        done_gate.refuted_landing(store, Namespace(pr="", commit=commit), _task())
    except SwarmError:
        return True
    return False
