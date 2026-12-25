# ok: feature-hive-report-completes-hand-started-master
def execution_report(redis, local_id: str, herdr) -> dict:
    listed = {slug: store.agents(slug) for slug in slugs}
    for slug in slugs:
        if master_start.complete(store, slug, listed[slug], herdr, local_id):
            listed[slug] = store.agents(slug)
    records = [(slug, agent) for slug in slugs for agent in listed[slug] if agent.execution_id]
    return {"executions": records}


# ruleid: feature-hive-report-completes-hand-started-master
def execution_report(redis, local_id: str, herdr) -> dict:
    listed = {slug: store.agents(slug) for slug in slugs}
    records = [(slug, agent) for slug in slugs for agent in listed[slug] if agent.execution_id]
    return {"executions": records}


# ruleid: feature-hive-report-completes-hand-started-master
def execution_report(redis, local_id: str, herdr) -> dict:
    listed = {slug: store.agents(slug) for slug in slugs}
    records = [(slug, agent) for slug in slugs for agent in listed[slug] if agent.execution_id]
    for slug in slugs:
        if master_start.complete(store, slug, listed[slug], herdr, local_id):
            listed[slug] = store.agents(slug)
    return {"executions": records}
