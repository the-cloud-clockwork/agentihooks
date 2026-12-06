def select_credential(environ: dict[str, str], options: list[object], live: object, excluded: set[str]) -> object:
    # ruleid: worker-routing-without-master-reservation
    tokens = ClaudeTokenSource(options, live, frozenset(excluded))
    return tokens


def select_credential(environ: dict[str, str], options: list[object], live: object, excluded: set[str]) -> object:
    held = reservation.for_worker(HARNESS, environ)
    others = reservation.other_logins_for_worker(HARNESS, environ)
    # ok: worker-routing-without-master-reservation
    tokens = ClaudeTokenSource(options, live, frozenset(excluded), held, others)
    return tokens


def select(pool: list[str], quotas: dict[str, object], sessions: dict[str, int], now: float, environ: dict[str, str]) -> object:
    # ruleid: worker-routing-without-master-reservation
    return CodexAccountSource(sessions=sessions).offer(pool, quotas, now)


def select(pool: list[str], quotas: dict[str, object], sessions: dict[str, int], now: float, environ: dict[str, str]) -> object:
    held = reservation.for_worker("codex", environ)
    # ok: worker-routing-without-master-reservation
    return CodexAccountSource(sessions=sessions, held=held).offer(pool, quotas, now)


def accounts(environ: dict[str, str], now: float, refresh: bool, redis: object | None) -> list[object]:
    if redis is not None:
        # ruleid: worker-routing-without-master-reservation
        return _global(environ, now, redis)
    # ruleid: worker-routing-without-master-reservation
    return _claude(environ, now, refresh) + _codex(environ, now, refresh)


def accounts(environ: dict[str, str], now: float, refresh: bool, redis: object | None) -> list[object]:
    rows = _global(environ, now, redis) if redis is not None else _claude(environ, now, refresh) + _codex(environ, now, refresh)
    # ok: worker-routing-without-master-reservation
    return reserved_accounts(rows, environ)


def worker_accounts(environ: dict[str, str], now: float, refresh: bool) -> list[object]:
    # ruleid: worker-routing-without-master-reservation
    return _claude(environ, now, refresh, worker=True) + _codex(environ, now, refresh)


def worker_accounts(environ: dict[str, str], now: float, refresh: bool) -> list[object]:
    # ok: worker-routing-without-master-reservation
    return reserved_accounts(_claude(environ, now, refresh, worker=True) + _codex(environ, now, refresh), environ)
