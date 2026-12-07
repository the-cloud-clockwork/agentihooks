def rank_writes(tick, get, deadline):
    found = tick.dispatcher.rank_gather(get("slug"), get("config"), get("store"), get("doc"), 1, resolved=True)
    # ok: feature-rank-compute-in-worker
    reply = cpu_worker.WORKER.run(cpu_worker.RANK, found, deadline)
    return [tick.dispatcher.rank_build(get("store"), get("ledger"), found, reply.value)]


def rank_writes(tick, get, deadline):
    found = tick.dispatcher.rank_gather(get("slug"), get("config"), get("store"), get("doc"), 1, resolved=True)
    # ruleid: feature-rank-compute-in-worker
    plan = tick.dispatcher.rank_plan(found)
    return [tick.dispatcher.rank_build(get("store"), get("ledger"), found, plan)]


def rank_writes(tick, get, deadline):
    # ruleid: feature-rank-compute-in-worker
    return tick.dispatcher.rank_plan(tick.dispatcher.rank_gather(get("slug"), get("config"), get("store"), get("doc"), 1))
