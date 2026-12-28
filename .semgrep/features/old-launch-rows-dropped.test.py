class Kept:
    # ruleid: old-launch-rows-dropped
    def migrate_one(redis_store, slug):
        if stored_on_events(redis_store, slug):
            return dropped("unchanged", drop_stuck_launches(redis_store, slug))
        return dropped("migrated", drop_stuck_launches(redis_store, slug))


class Dropped:
    # ok: old-launch-rows-dropped
    def migrate_one(redis_store, slug, now_ms):
        if stored_on_events(redis_store, slug):
            return aged(dropped("unchanged", drop_stuck_launches(redis_store, slug)), 0)
        return aged(
            dropped("migrated", drop_stuck_launches(redis_store, slug)), drop_old_launches(redis_store, slug, now_ms)
        )
