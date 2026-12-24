def quiet(store, slug, master, now_ms):
    # ruleid: feature-one-reader-of-his-typed-time
    last = idle.last_prompt(store.redis, slug, master.name)
    return last is None or now_ms - last > 300_000


def asks(store, slug, master, now_ms):
    # ok: feature-one-reader-of-his-typed-time
    return not operator_grace.held(store.redis, slug, master.name, now_ms)
