def select_credential(environ: dict[str, str], options: list[object], live: object, excluded: set[str]) -> object:
    # ruleid: worker-routing-without-slot-gate
    tokens = ClaudeTokenSource(options, live, frozenset(excluded))
    return tokens


def select_credential(environ: dict[str, str], options: list[object], live: object, excluded: set[str]) -> object:
    gate = reservation.slot_gate(HARNESS, environ)
    # ok: worker-routing-without-slot-gate
    tokens = ClaudeTokenSource(options, live, frozenset(excluded), gate)
    return tokens


def select(pool: list[str], quotas: dict[str, object], sessions: dict[str, int], now: float, environ: dict[str, str]) -> object:
    # ruleid: worker-routing-without-slot-gate
    return CodexAccountSource(sessions=sessions).offer(pool, quotas, now)


def select(pool: list[str], quotas: dict[str, object], sessions: dict[str, int], now: float, environ: dict[str, str]) -> object:
    gate = reservation.slot_gate("codex", environ)
    # ok: worker-routing-without-slot-gate
    return CodexAccountSource(sessions=sessions, gate=gate).offer(pool, quotas, now)


def accounts(environ: dict[str, str], now: float, refresh: bool, redis: object | None) -> list[object]:
    if redis is not None:
        # ruleid: worker-routing-without-slot-gate
        return _global(environ, now, redis)
    # ruleid: worker-routing-without-slot-gate
    return _claude(environ, now, refresh) + _codex(environ, now, refresh)


def accounts(environ: dict[str, str], now: float, refresh: bool, redis: object | None) -> list[object]:
    rows = _global(environ, now, redis) if redis is not None else _claude(environ, now, refresh) + _codex(environ, now, refresh)
    # ok: worker-routing-without-slot-gate
    return reserved_accounts(rows, environ)


def worker_accounts(environ: dict[str, str], now: float, refresh: bool) -> list[object]:
    # ruleid: worker-routing-without-slot-gate
    return _claude(environ, now, refresh, worker=True) + _codex(environ, now, refresh)


def worker_accounts(environ: dict[str, str], now: float, refresh: bool) -> list[object]:
    # ok: worker-routing-without-slot-gate
    return reserved_accounts(_claude(environ, now, refresh, worker=True) + _codex(environ, now, refresh), environ)


# ruleid: worker-routing-without-slot-gate
def reserved_accounts(rows: list[object], environ: dict[str, str]) -> list[object]:
    return rows


# ok: worker-routing-without-slot-gate
def reserved_accounts(rows: list[object], environ: dict[str, str]) -> list[object]:
    for harness in LABELS:
        rows = reserve(rows, reservation.slot_gate(harness, environ))
    return rows


# ok: worker-routing-without-slot-gate
def reserved_accounts(rows: list[object], environ: dict[str, str]) -> list[object]:
    for gate in reservation.slot_gates(LABELS, environ):
        rows = reserve(rows, gate)
    return rows


# ruleid: worker-routing-without-slot-gate
def reserved_accounts(rows: list[object], environ: dict[str, str]) -> list[object]:
    for gate in reservation.slot_gates(("claude",), environ):
        rows = reserve(rows, gate)
    return rows


# ruleid: worker-routing-without-slot-gate
def reserved_accounts(rows: list[object], environ: dict[str, str]) -> list[object]:
    for gate in reservation.slot_gates(LABELS, environ):
        reserve(rows, gate)
    return rows


def forced(environ: dict[str, str], route: str) -> object:
    # ruleid: worker-routing-without-slot-gate
    return RouteDecision(credential_for_slug(discover_credentials(environ), route), None, "forced")


def forced(environ: dict[str, str], route: str) -> object:
    # ok: worker-routing-without-slot-gate
    return _forced_credential(credential_for_slug(discover_credentials(environ), route), environ)


def forced(environ: dict[str, str], route: str) -> object:
    # ok: worker-routing-without-slot-gate
    return RouteDecision(None, None, "forced", kind=API)

