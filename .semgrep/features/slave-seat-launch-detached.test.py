def run(slug, config, store, runtime, doc, now_ms):
    # ruleid: feature-slave-seat-launch-detached
    return [_place(slug, config, store, runtime, "slave", None, now_ms)]


def run(slug, config, store, runtime, doc, now_ms):
    # ok: feature-slave-seat-launch-detached
    return seat_launch.start(slug, config, store, runtime, seat_launch.SeatClaim("slave", "slave", {}), now_ms)


def _keep_seats(slug, config, store, runtime, doc, now_ms, ledger):
    # ruleid: feature-slave-seat-launch-detached
    return [_place(slug, config, store, runtime, "slave", None, now_ms)]
