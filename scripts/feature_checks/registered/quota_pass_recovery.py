from collections.abc import Callable
from typing import Any


def quota_pass_recovery() -> bool:
    from threading import Lock
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    from scripts.swarm import capacity, naming, quota_notice, tick
    from scripts.tick import cpu_worker, quota_path
    from scripts.tick.deadline import Deadline

    proof_slug: Callable[[dict[str, str]], str] = getattr(naming, "proof_slug")
    slug = proof_slug(
        {
            "AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "323133", 1),
            "AGENTIHOOKS_SWARM_TASK": "quota-check-reads-lock",
        }
    )
    reset = 1798329599
    readings: list[int] = []
    held: list[bool] = []
    lock = Lock()

    def moving(*args: Any) -> dict[str, Any]:
        held.append(lock.locked())
        readings.append(reset + len(readings) * 7 * 24 * 3600)
        return {"prepared": {}, "numeric": {"week_resets_at": readings[-1]}, "details": {}}

    runtime = SimpleNamespace(quota_snapshot=None, quota_accept=Mock(return_value={}))
    reply = SimpleNamespace(value={}, pid=0, cpu_s=0.0)
    with (
        patch.object(tick, "PLACING", lock),
        patch.object(tick.panic, "state", Mock(return_value=None)),
        patch.object(quota_path, "gather", moving),
        patch.object(cpu_worker.WORKER, "run", Mock(return_value=reply)),
        patch.object(capacity, "apply", Mock(return_value=["stored"])),
        patch.object(quota_notice, "notices", Mock(return_value=[])),
    ):
        store = SimpleNamespace(config=Mock(return_value=None), agents=Mock(return_value=[]))
        stored = quota_path.refresh(slug, None, store, None, runtime, 0, Deadline.after(60))
    return stored == ["stored"] and readings == [reset] and held == [False]


check = quota_pass_recovery
