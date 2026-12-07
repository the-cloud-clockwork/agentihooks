def rank_writes(tick, slug, config, store, ledger, doc, now_ms, deadline):
    found = tick.dispatcher.rank_gather(slug, config, store, doc, now_ms, resolved=True)
    # ok: feature-rank-compute-in-worker
    reply = cpu_worker.WORKER.run(cpu_worker.RANK, found, deadline)
    return [tick.dispatcher.rank_build(store, ledger, found, reply.value)]


def rank_writes(tick, slug, config, store, ledger, doc, now_ms, deadline):
    found = tick.dispatcher.rank_gather(slug, config, store, doc, now_ms, resolved=True)
    # ruleid: feature-rank-compute-in-worker
    plan = tick.dispatcher.rank_plan(found)
    return [tick.dispatcher.rank_build(store, ledger, found, plan)]


def rank_writes(tick, slug, config, store, ledger, doc, now_ms, deadline):
    # ruleid: feature-rank-compute-in-worker
    return [tick.dispatcher.rank_decision(slug, config, store, ledger, doc, now_ms)]
