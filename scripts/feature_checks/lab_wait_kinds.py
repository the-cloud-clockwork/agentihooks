from scripts.doctor import lab
from scripts.swarm import lab_capacity

NOW = 1_800_000


def _found(kind: str, wait_s: int = 1500, at: int = NOW, limit: int = 20) -> list[tuple[str, int]]:
    block = {
        "at": at,
        "error": "",
        "capacity": {"classes": {kind: {"predicted_wait_s": wait_s}}},
    }
    return [(finding.kind, finding.measure) for finding in lab.findings("probe", block, NOW, lab.Limits(limit))]


def told() -> bool:
    for kind in ("hotfix", "queue", "promotion"):
        if _found(kind) != [("lab behind", 25)]:
            return False
        if _found(kind, wait_s=1200) or _found(kind, limit=25):
            return False
        if _found(kind, at=NOW - lab_capacity.FRESH_MS - 1):
            return False
    return not any(_found(kind) for kind in ("pull_request", "backfill"))
