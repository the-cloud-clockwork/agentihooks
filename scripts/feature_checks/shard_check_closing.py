"""Live check that the installed promotion watch folds a shard check closed red for a lost test leg into the outage, and
reports one closed red beside no lost leg."""

from typing import Any, cast

SHARD = "unit (3.12, 9)"
CHECK = "shard-check (3.12)"
CLOSING = "Require every planned shard to pass"


def _causes(leg_step: str) -> list[str]:
    """The names the watch keeps for a test leg that failed at ``leg_step`` and a shard check red at its last step."""
    from scripts.swarm import promotion_watch

    watch = cast(Any, promotion_watch)
    failed = {SHARD: leg_step, CHECK: CLOSING}
    jobs = {name: {"name": name, "steps": [{"name": step, "conclusion": "failure"}]} for name, step in failed.items()}
    found = [(name, watch.cause("/repo", job)) for name, job in jobs.items()]
    return [name for name, _ in watch.outages(found, jobs, {})]


def folded() -> bool:
    """Whether the closed shard check is no cause beside a lost leg and stays one beside a leg that ran and failed."""
    from scripts.swarm.promotion_watch import SETUP_STEP, TEST_STEP

    return CHECK not in _causes(SETUP_STEP) and CHECK in _causes(TEST_STEP)
