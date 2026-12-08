# ruleid: feature-worker-master-slot-gate
WORKER_WEEK_LEFT = 30.0

# ok: feature-worker-master-slot-gate
WORKER_WEEK_LEFT = 70.0


class SlotGate:
    # ruleid: feature-worker-master-slot-gate
    def closes(self, slug: str, week_left: float | None) -> bool:
        return self.masters > 0 and account_key(slug) in self.accounts and week_left is not None and week_left <= WORKER_WEEK_LEFT


class SlotGate:
    # ok: feature-worker-master-slot-gate
    def closes(self, slug: str, week_left: float | None) -> bool:
        return self.unavailable or (account_key(slug) in self.accounts and (week_left is None or week_left <= WORKER_WEEK_LEFT))
