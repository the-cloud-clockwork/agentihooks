from contextvars import Context
from typing import Any, cast

from scripts import seat_priority as policy
from scripts.feature_checks.successor_remote_slot import Records
from scripts.hive import admission
from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
from scripts.swarm import naming

SLUG = "priority-proof-swarm"
MASTER, EXPERT, WORKER, OLDER = (
    naming.build(role, "a1b2c3", number) for number, role in enumerate(("master", "expert", "engineer", "engineer"), 1)
)


def _play(resource: str) -> bool:
    records = Records()
    records.put(GATE, ON_RECORDS.encode())
    redis = StoreClient(lambda: cast(Any, records))
    expert = policy.Request(SLUG, EXPERT, "expert", hive="proof-hive")
    worker = policy.Request(SLUG, WORKER, "eng", predecessor=OLDER, hive="proof-hive")
    master = policy.Request(SLUG, MASTER, "master", hive="proof-hive")
    full = policy.Resource(resource, 1, 1, detail="physical cap")
    candidates = (
        policy.Candidate(WORKER, "eng", "waiting", 20, True),
        policy.Candidate(OLDER, "eng", "idle", 10, True),
    )
    first = policy.decide(redis, expert, full, now_ms=1000, candidates=candidates)
    if first.allowed or first.handover is None or first.handover.name != OLDER:
        return False
    open_room = policy.Resource(resource, 0, 1)
    if policy.decide(redis, worker, open_room, now_ms=1001).allowed:
        return False
    if not policy.decide(redis, master, open_room, now_ms=1002).allowed:
        return False
    if not policy.decide(redis, master, policy.Resource(resource, 1, 1, 1), now_ms=1003).allowed:
        return False
    late = policy.decide(redis, expert, full, now_ms=121000)
    repeated = policy.decide(redis, expert, full, now_ms=121001)
    if not late.overdue or repeated.overdue or late.reason != "physical cap":
        return False
    policy.clear(redis, expert)
    if not policy.decide(redis, worker, open_room, now_ms=121002).allowed:
        return False
    elsewhere = policy.Request(SLUG, EXPERT, "expert", hive="other-hive", required_hive="proof-hive")
    if policy.decide(redis, elsewhere, open_room, now_ms=121003).allowed:
        return False
    if resource.startswith("hive:"):
        policy.clear(redis, elsewhere)
        member = f"{SLUG}/{WORKER}"
        if not admission.reserve(redis, "proof-hive", member, 1, request=worker)[0]:
            return False
        if not admission.reserve(redis, "proof-hive", member, 1, request=worker)[0]:
            return False
        admission.release(redis, "proof-hive", member)
    return True


def holds() -> bool:
    return all(Context().run(_play, resource) for resource in ("hive:proof-hive", "account:claude:proof"))


if __name__ == "__main__":
    raise SystemExit(0 if holds() else 1)
