from types import SimpleNamespace
from typing import Any, cast

from scripts.swarm import naming


def _case(waiting: str, arriving: bool) -> bool:
    from scripts.hub.admission import Admission
    from scripts.swarm_ledger import ledger_tasks

    name = naming.build("engineer", "a1b2c3", 1)
    slug = naming.proof_slug({"AGENTIHOOKS_AGENT_NAME": name, "AGENTIHOOKS_SWARM_TASK": "claim-fresh-wait"})
    offered: dict[str, Any] = {
        "id": "claim",
        "state": "open",
        "claimed_by": "",
        "claim_generation": 0,
        "awaiting": waiting,
    }
    live = {**offered, "awaiting": "fresh" if arriving else waiting}
    released: list[tuple[str, str, str]] = []

    def update_task(_slug: str, _task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        if not ledger_tasks._guarded(live, guards):
            live.update(fields)
        return dict(live)

    def config(_slug: str) -> SimpleNamespace:
        return SimpleNamespace(lanes={})

    def unclaim(swarm: str, task_id: str, owner: str) -> None:
        released.append((swarm, task_id, owner))

    hub = SimpleNamespace(
        store=SimpleNamespace(config=config), ledger=SimpleNamespace(update_task=update_task), _unclaim=unclaim
    )
    found = Admission._mark(cast(Any, hub), slug, {"task": "claim", "lane": "eng", "generation": 0}, offered, name)
    if arriving:
        return (
            found is None
            and live["state"] == "open"
            and live["claimed_by"] == ""
            and live["awaiting"] == "fresh"
            and released == [(slug, "claim", name)]
        )
    return found is not None and live["claimed_by"] == name and live["awaiting"] == waiting and not released


def refused() -> bool:
    return all(_case(waiting, arriving) for waiting in ("", "fix", "verify") for arriving in (False, True))
