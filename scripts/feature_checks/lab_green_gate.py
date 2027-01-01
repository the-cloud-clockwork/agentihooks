"""Live check that the installed CI lab keeps the place of a dev head whose full gate ended green when a later gate run
names another head, asked of its waiting heads over records in memory."""

import json
from typing import Any, cast


def kept() -> bool:
    """Whether the green head waits beside the head a later gate run names and goes first, and a head whose gate has not
    ended green gives its place away."""
    from types import SimpleNamespace

    from scripts.ci_lab import named_heads, webhooks
    from scripts.ci_lab.inbox import Head
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority
    from scripts.ci_lab.waiting_heads import WAITING
    from scripts.swarm import fresh_proof

    proof, repo = cast(Any, fresh_proof), "https://github.com/example/repo"
    green, running, later = "a" * 40, "b" * 40, "c" * 40
    client = proof._lab_client(proof._LabRecords())

    def ungraded(head: str) -> list[dict[str, Any]]:
        return []

    engine = cast(Any, SimpleNamespace(client=client, grades_of=ungraded))
    for head in (green, running, later):
        named_heads.hold(engine, GradeRequest(repo, head, "", Priority.PROMOTION, "app", False), "dev", 1)
    check = {
        "name": "Promotion ready",
        "app": {"slug": "github-actions"},
        "conclusion": "success",
        "head_sha": green,
    }
    for head in (green, running, later):
        gate = GradeRequest(repo, head, "", Priority.PULL_REQUEST, "app", False, gate=True)
        named_heads.hold(engine, gate, f"gate/{head}", 2)
        if head == green:
            for event in webhooks.gate_heads({"repository": {"html_url": repo}, "check_run": check}, "app"):
                named_heads.hold_green(engine, Head(event, "", asked_ms=3), 3)
    waiting = client.hgetall(WAITING)
    first = [name for name in waiting if not named_heads.waits_behind(waiting, name, repo)]
    heads = {name: json.loads(raw)["request"]["head"] for name, raw in waiting.items()}
    return sorted(heads.values()) == [green, later] and [heads[name] for name in first] == [green]
