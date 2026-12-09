def bad(store, ledger, runtime, tick, watch):
    # ruleid: feature-night-watch-worker-pure
    store.redis.set("marks", "old")
    # ruleid: feature-night-watch-worker-pure
    watch.respawn()
    # ruleid: feature-night-watch-worker-pure
    watch.mail("subject", "body")
    # ruleid: feature-night-watch-worker-pure
    ledger.raise_alert("swarm", "source", "text")
    # ruleid: feature-night-watch-worker-pure
    ledger.close_alert("swarm", "alert", "outcome")
    # ruleid: feature-night-watch-worker-pure
    tick.finish_dead_starting(store)
    # ruleid: feature-night-watch-worker-pure
    tick._master("swarm")
    # ruleid: feature-night-watch-worker-pure
    runtime.live_names()
    # ruleid: feature-night-watch-worker-pure
    store.agents("swarm")
    # ruleid: feature-night-watch-worker-pure
    store.config("swarm")


def good(snapshot):
    # ok: feature-night-watch-worker-pure
    return {"state": snapshot["marks"], "actions": [("respawn", "empty seat")]}
