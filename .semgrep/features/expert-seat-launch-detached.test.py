def _launch(slug, config, store, runtime, lineage, now_ms):
    # ruleid: feature-expert-seat-launch-detached
    return [launch(slug, config, store, runtime, lineage.id, now_ms)]


def _launch(slug, config, store, runtime, lineage, now_ms):
    # ruleid: feature-expert-seat-launch-detached
    return SEAT.seat_spawn.place_seat(slug, config, store, runtime, seat, now_ms, prepare)


def _launch(slug, config, store, runtime, lineage, now_ms):
    # ruleid: feature-expert-seat-launch-detached
    return seat_spawn.place(slug, config, store, runtime, "expert", now_ms, prepare)


def _launch(slug, config, store, runtime, lineage, now_ms):
    # ok: feature-expert-seat-launch-detached
    return seat_launch.start(slug, config, store, runtime, seat_launch.SeatClaim("expert", lineage.id, {}), now_ms)


def launch(slug, config, store, runtime, name, now_ms):
    # ok: feature-expert-seat-launch-detached
    return SEAT.seat_spawn.place_seat(slug, config, store, runtime, seat, now_ms, prepare)
