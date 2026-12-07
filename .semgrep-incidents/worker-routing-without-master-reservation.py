def select_credential(environ, options, live, excluded):
    # ruleid: worker-routing-without-master-reservation
    tokens = ClaudeTokenSource(options, live, frozenset(excluded))
    return tokens


def select_credential(environ, options, live, excluded):
    held = reservation.for_worker(HARNESS, environ)
    others = reservation.other_logins_for_worker(HARNESS, environ)
    # ok: worker-routing-without-master-reservation
    tokens = ClaudeTokenSource(options, live, frozenset(excluded), held, others)
    return tokens


def select(pool, quotas, sessions, now, environ):
    # ruleid: worker-routing-without-master-reservation
    return CodexAccountSource(sessions=sessions).offer(pool, quotas, now)


def select(pool, quotas, sessions, now, environ):
    held = reservation.for_worker("codex", environ)
    # ok: worker-routing-without-master-reservation
    return CodexAccountSource(sessions=sessions, held=held).offer(pool, quotas, now)


def accounts(environ, now, refresh, redis):
    if redis is not None:
        # ruleid: worker-routing-without-master-reservation
        return _global(environ, now, redis)
    # ruleid: worker-routing-without-master-reservation
    return _claude(environ, now, refresh) + _codex(environ, now, refresh)


def accounts(environ, now, refresh, redis):
    rows = _global(environ, now, redis) if redis is not None else _claude(environ, now, refresh) + _codex(environ, now, refresh)
    # ok: worker-routing-without-master-reservation
    return reserved_accounts(rows, environ)


def worker_accounts(environ, now, refresh):
    # ruleid: worker-routing-without-master-reservation
    return _claude(environ, now, refresh, worker=True) + _codex(environ, now, refresh)


def worker_accounts(environ, now, refresh):
    # ok: worker-routing-without-master-reservation
    return reserved_accounts(_claude(environ, now, refresh, worker=True) + _codex(environ, now, refresh), environ)
