def run(slug, config, store, runtime, doc, now_ms, limit=None):
    # ruleid: feature-master-fill-launch-detached
    return [_place(slug, config, store, runtime, "master-2", now_ms, doc)]


def run(slug, config, store, runtime, doc, now_ms, limit=None):
    # ok: feature-master-fill-launch-detached
    return seat_launch.start(slug, config, store, runtime, seat_launch.SeatClaim("master", "master-2", {}), now_ms)


def _fill(slug, config, store, runtime, doc, now_ms, count):
    # ruleid: feature-master-fill-launch-detached
    return [_place(slug, config, store, runtime, "master-2", now_ms, doc)]
