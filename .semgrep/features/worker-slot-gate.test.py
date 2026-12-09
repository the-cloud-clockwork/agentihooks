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
        return account_key(slug) in self.accounts and week_left is not None and week_left <= WORKER_WEEK_LEFT


def slot_gate(harness, environ):
    accounts = master_account.load_logins(environ)
    declared = frozenset(account_key(each.slug) for each in accounts if each.harness == harness)
    # ruleid: feature-worker-master-slot-gate-live-master
    return SlotGate(harness, declared)


def slot_gate(harness, environ):
    accounts = master_account.load_logins(environ)
    declared = frozenset(account_key(each.slug) for each in accounts if each.harness == harness)
    # ok: feature-worker-master-slot-gate-live-master
    return SlotGate(harness, declared & live_master_accounts(harness, environ))
