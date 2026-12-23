"""Room left on each stored claude ai master login, from its own sessions' quota snapshots and the router cache."""

from typing import Any, cast


def _used(value: object, reset: object, now: float) -> float:
    if not isinstance(value, (int, float)):
        return 0.0
    return 0.0 if isinstance(reset, (int, float)) and reset <= now else float(value)


def _readings(account: str) -> list[tuple[float, object, object, object, object]]:
    from hooks.context import quota_usage
    from scripts.claude_quota_balancer import cached_observations

    found = [
        (observed, r.five_hour.used, r.five_hour.resets_at, r.seven_day.used, r.seven_day.resets_at)
        for observed, r in cached_observations()
        if r.account == account
    ]
    snapshot = quota_usage.latest_snapshot(account)
    if snapshot:
        updated, limits = snapshot
        five, week = limits.get("five_hour") or {}, limits.get("seven_day") or {}
        found.append(
            (
                updated,
                five.get("used_percentage"),
                five.get("resets_at"),
                week.get("used_percentage"),
                week.get("resets_at"),
            )
        )
    return found


def usage(account: str, now: float) -> tuple[float, float, float]:
    """Five hour and week percent used and when they were seen; a login never seen reads as unused."""
    found = _readings(account)
    if not found:
        return 0.0, 0.0, 0.0
    observed, five, five_reset, week, week_reset = max(found, key=lambda reading: reading[0])
    return _used(five, five_reset, now), _used(week, week_reset, now), observed


def left(account: str, now: float) -> float:
    five, week, _ = usage(account, now)
    return 100.0 - max(five, week)


def week_left(account: str, now: float) -> float:
    """Week-only room, ignoring the five hour window: Claude Max logins carry no five hour limit."""
    _, week, _ = usage(account, now)
    return 100.0 - week


def fable_usage(account: str, now: float) -> str:
    from datetime import datetime, timezone

    from hooks.context import quota_usage
    from scripts import session_bands
    from scripts.claude_quota_balancer import cached_observations

    found: list[tuple[float, float | None, int | None]] = [
        (observed, result.fable.used, result.fable.resets_at)
        for observed, result in cached_observations(include_fable=True)
        if result.account == account
    ]
    module: Any = quota_usage
    snapshot = cast("tuple[float, dict[str, Any]] | None", module.latest_snapshot(account))
    if snapshot:
        observed, limits = snapshot
        window = cast("dict[str, Any]", limits.get("seven_day_overage_included") or {})
        used_percentage = cast("float | None", window.get("used_percentage"))
        if isinstance(used_percentage, (int, float)):
            found.append((observed, used_percentage, cast("int | None", window.get("resets_at"))))
    if not found:
        return "Fable unknown, reset unknown, age unknown"
    observed, used, reset = max(found, key=lambda reading: reading[0])
    age = max(0, int(now - observed))
    when = datetime.fromtimestamp(reset, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if reset else "unknown"
    stale = not session_bands.fresh(observed, now)
    left = session_bands.left(used, reset, now)
    value = f"{left:.0f}% left" if left is not None and (not stale or used == 100) else "unknown"
    return f"Fable {value}, reset {when}, age {age}s" + (" stale" if stale else "")
