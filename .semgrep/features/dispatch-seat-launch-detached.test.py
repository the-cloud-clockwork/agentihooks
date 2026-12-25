def run(slug, config, store, runtime, doc, now_ms, sleeping=False):
    # ruleid: feature-dispatch-seat-launch-detached
    return [launch(slug, config, store, runtime, {"triggers": []}, now_ms)]


def run(slug, config, store, runtime, doc, now_ms, sleeping=False):
    # ruleid: feature-dispatch-seat-launch-detached
    return seat_spawn.place(slug, config, store, runtime, "dispatch", now_ms, prepare)


def run(slug, config, store, runtime, doc, now_ms, sleeping=False):
    # ok: feature-dispatch-seat-launch-detached
    return seat_launch.start(slug, config, store, runtime, seat_launch.SeatClaim("dispatch", "dispatcher", {}), now_ms)


def _settle(slug, config, store, runtime, doc, found, now):
    # ruleid: feature-dispatch-seat-launch-detached
    return seat_spawn.place(slug, config, store, runtime, "dispatch", now, prepare)


def launch(slug, config, store, runtime, payload, now_ms):
    # ok: feature-dispatch-seat-launch-detached
    return seat_spawn.place(slug, config, store, runtime, "dispatch", now_ms, prepare)
