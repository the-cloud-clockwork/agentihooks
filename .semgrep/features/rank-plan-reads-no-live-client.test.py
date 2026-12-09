def _plan(found):
    # ok: feature-rank-plan-reads-no-live-client
    heads = _heads(found.capacity, found.config, [], {}, {})
    return {"landed": heads, "steps": []}


def _plan(found):
    # ruleid: feature-rank-plan-reads-no-live-client
    decision = capacity.read(found.store, found.slug)
    return {"landed": decision, "steps": []}


def rank_plan(found):
    # ruleid: feature-rank-plan-reads-no-live-client
    head = found.store.redis.get("head")
    return {"landed": head, "steps": []}
