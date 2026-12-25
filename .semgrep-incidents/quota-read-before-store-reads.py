def unfed(runtime: object, config: object, agents: list) -> dict:
    # ruleid: quota-read-before-store-reads
    return runtime.quota_capacity(config, agents, 1.0)


def unfed_snapshot(runtime: object, config: object, agents: list) -> tuple:
    # ruleid: quota-read-before-store-reads
    return runtime.quota_snapshot(config, agents, 1.0)


def unfed_reader(runtime: object, config: object, agents: list) -> dict | None:
    reader = getattr(runtime, "quota_capacity", None)
    if reader is None:
        return None
    # ruleid: quota-read-before-store-reads
    return reader(config, agents, 1.0)


def unfed_walrus_reader(runtime: object, config: object, agents: list) -> dict:
    if reader := getattr(runtime, "quota_capacity", None):
        runtime.quota_previous({})
        # ruleid: quota-read-before-store-reads
        decision = reader(config, agents, 1.0)
    else:
        decision = {}
    return decision


def unfed_method(runtime: object, config: object, agents: list) -> dict:
    read = runtime.quota_capacity
    # ruleid: quota-read-before-store-reads
    return read(config, agents, 1.0)


def fed_too_late(runtime: object, store: object, config: object, agents: list) -> dict:
    # ruleid: quota-read-before-store-reads
    decision = runtime.quota_capacity(config, agents, 1.0)
    capacity.feed_spent(runtime, store, 1_000)
    return decision


def another_runtime_fed(runtime: object, other: object, store: object, config: object, agents: list) -> dict:
    capacity.feed_spent(other, store, 1_000)
    # ruleid: quota-read-before-store-reads
    return runtime.quota_capacity(config, agents, 1.0)


def fed_on_one_branch(runtime: object, store: object, config: object, agents: list, live: bool) -> dict:
    if live:
        capacity.feed_spent(runtime, store, 1_000)
    # ruleid: quota-read-before-store-reads
    return runtime.quota_capacity(config, agents, 1.0)


def prepared_too_late(slug: str, config: object, store: object, ledger: object, runtime: object, now_ms: int) -> tuple:
    with timing.step("quota prepare", report=False):
        # ruleid: quota-read-before-store-reads
        read = runtime.quota_snapshot(config, [], now_ms / 1000)
        found = capacity.prepare(slug, config, store, ledger, runtime, now_ms)
    return read, found


class UnfedRuntime:
    def spawn(self, config: object, agents: list) -> tuple:
        # ruleid: quota-read-before-store-reads
        return self.quota_snapshot(config, agents, 1.0)


def eligible(runtime: object, store: object, config: object, agents: list) -> dict:
    if reader := getattr(runtime, "quota_capacity", None):
        runtime.quota_previous(capacity.read(store, "sw"))
        capacity.feed_spent(runtime, store, 1_000)
        # ok: quota-read-before-store-reads
        decision = reader(config, agents, 1.0, refresh=False)
    else:
        decision = {}
    return decision


def new_master(runtime: object, store: object, config: object) -> object:
    try:
        capacity.feed_spent(runtime, store, 1_000)
        if reader := getattr(runtime, "quota_capacity", None):
            # ok: quota-read-before-store-reads
            reader(config, store.agents("sw"), 1.0)
        return runtime.spawn(config, "master")
    except Exception as exc:
        raise SwarmError("the new master could not start") from exc


def apply(
    slug: str, config: object, store: object, ledger: object, runtime: object, now_ms: int, prepared: dict | None
) -> dict | None:
    reader = getattr(runtime, "quota_capacity", None)
    if reader is None:
        return None
    found = prepared if prepared is not None else prepare(slug, config, store, ledger, runtime, now_ms)
    decision = found.get("decision")
    if decision is None:
        # ok: quota-read-before-store-reads
        decision = reader(config, found["agents"], now_ms / 1000, found["demand"], found["requirements"])
    return decision


def gather(slug: str, config: object, store: object, ledger: object, runtime: object, now_ms: int) -> tuple:
    with timing.step("quota prepare", report=False):
        found = capacity.prepare(slug, config, store, ledger, runtime, now_ms)
    with timing.step("quota accounts", report=False):
        # ok: quota-read-before-store-reads
        numeric, details = runtime.quota_snapshot(config, found["agents"], now_ms / 1000)
    return numeric, details


def observed(runtime: object) -> bool:
    # ok: quota-read-before-store-reads
    return getattr(runtime, "quota_capacity", None) is not None


class HerdrRuntime:
    def quota_capacity(self, config: object, agents: list, now: float) -> dict:
        # ok: quota-read-before-store-reads
        numeric, details = self.quota_snapshot(config, agents, now)
        return self.quota_accept(quota_compute.compute(numeric), details)
