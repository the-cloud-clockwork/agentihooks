def rank_writes(tick, get, deadline):
    found = tick.dispatcher.rank_gather(get("slug"), get("config"), get("store"), get("doc"), 1, resolved=True)
    # ruleid: feature-rank-worker-payload-bounded
    return cpu_worker.WORKER.run(RANK_JOB, found, deadline)


def rank_writes(tick, get, deadline):
    # ruleid: feature-rank-worker-payload-bounded
    return cpu_worker.WORKER.run(RANK_JOB, get("doc"), deadline)


def rank_writes(tick, get, deadline):
    # ruleid: feature-rank-worker-payload-bounded
    return cpu_worker.WORKER.run(RANK_JOB, found.doc, deadline)


def rank_writes(tick, get, deadline):
    # ruleid: feature-rank-worker-payload-bounded
    return cpu_worker.WORKER.run(RANK_JOB, tick.dispatcher.rank_gather("s", config, store, doc, 1), deadline)


def rank_writes(tick, get, deadline):
    # ok: feature-rank-worker-payload-bounded
    return cpu_worker.WORKER.run(RANK_JOB, tick.dispatcher.rank_payload(found), deadline)


def rank_writes(tick, get, deadline):
    projected = tick.dispatcher.rank_payload(found)
    # ruleid: feature-rank-worker-payload-bounded
    return cpu_worker.WORKER.run(RANK_JOB, projected, deadline)


def rank_writes(tick, get, deadline):
    projected = tick.dispatcher.rank_payload(found)
    projected = found
    # ruleid: feature-rank-worker-payload-bounded
    return cpu_worker.WORKER.run(RANK_JOB, projected, deadline)
