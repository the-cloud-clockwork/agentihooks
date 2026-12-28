def _current(store, slug, material: dict) -> bool:
    # ruleid: swarm-page-views-read-once
    occupant = store.execution_occupants(slug).get(material["seat"])
    return occupant is not None


def looped(store, slug, found):
    latest = {}
    for shown in found:
        # ruleid: swarm-page-views-read-once
        if store.execution_occupants(slug).get(shown["seat"]):
            latest[shown["seat"]] = shown
    return latest


def pod_cards(store, slug, found):
    # ok: swarm-page-views-read-once
    occupants = store.execution_occupants(slug) if found else {}
    return [shown for shown in found if shown["seat"] in occupants]


class Each:
    def view(store, slug, now):
        return {
            # ruleid: swarm-page-views-read-once
            agent.name: _pending(store, slug, store.redis, agent.name, now)
            for agent in store.agents(slug)
        }


class Once:
    def view(store, slug, now):
        pending = store.redis.hgetall(_key(store, slug, "pending"))
        # ok: swarm-page-views-read-once
        return {
            agent.name: _unsettled(store, slug, store.redis, pending.get(agent.name), now)
            for agent in store.agents(slug)
        }


def control(store, slug, pipe, name, now):
    # ok: swarm-page-views-read-once
    return _pending(store, slug, pipe, name, now)
