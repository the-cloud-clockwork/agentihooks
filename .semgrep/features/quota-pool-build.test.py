def _pool_bypassed_in_cmd_claude(environ):
    # ruleid: quota-pool-toggle
    return environ.get("AGENTIHOOKS_QUOTA_POOL", "true")


def _pool_checked_through_its_module(environ):
    from scripts.routing import quota_pool

    # ok: quota-pool-toggle
    return quota_pool.enabled(environ)


def _preference_path_reopened_in_cmd_claude(home):
    # ruleid: bare-login-fallback-preference
    return home / "launch-preference.json"


def _preference_read_through_its_module(environ):
    from scripts.routing import launch_preference

    # ok: bare-login-fallback-preference
    return launch_preference.preferred("claude", environ)


def _override_read_in_execute_native(environ):
    # ruleid: custom-launch-command
    return environ.get("AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC", "")


def _override_read_through_its_module(environ):
    from scripts.routing import launch_override

    # ok: custom-launch-command
    return launch_override.command("claude", environ)


def _worker_cap_rebanded_in_capacity(five):
    # ruleid: worker-cap-exhaustion
    return session_bands.five_hour_cap(five)


def _worker_cap_through_its_module(week, environ):
    from scripts import session_bands

    # ok: worker-cap-exhaustion
    return session_bands.worker_cap(week, environ)


def _worker_cap_gated_on_five_hours(five, week, environ):
    # ruleid: week-only-worker-caps
    return session_bands.worker_cap(five, week, environ)


def _drain_on_the_five_hour_floor(five):
    # ruleid: week-only-worker-caps
    return five < session_bands.HANDOFF_FIVE


def _cap_from_both_windows(five, week):
    # ruleid: week-only-worker-caps
    return session_bands.cap(five, week)


def _routing_on_the_lower_window(five, week):
    # ruleid: week-only-worker-caps
    return quota_state.claude_left(five, week)


def _spend_order_on_five_hours(five, resets_at):
    # ruleid: week-only-worker-caps
    return session_bands.spend_by(five, resets_at)


def _drain_on_the_five_hour_window(five):
    # ruleid: week-only-worker-caps
    return quota_state.draining(five, 5.0)


def _drain_on_the_reading_five_hour_window(reading):
    # ruleid: week-only-worker-caps
    return quota_state.draining(reading.five_left)


def _room_on_the_lower_window(five, week):
    # ruleid: week-only-worker-caps
    return min(five, week)


def _routing_on_the_lower_window_named_last(five, week):
    # ruleid: week-only-worker-caps
    return min(week, five)


def _reading_room_on_the_lower_window(reading):
    # ruleid: week-only-worker-caps
    return min(reading.five_left, reading.week_left)


def _drain_freshness_on_the_five_hour_reset(account, now):
    # ruleid: week-only-worker-caps
    return quota_freshness.stale(account.get("observed_at"), (account.get("five_resets_at"), account.get("week_resets_at")), now)


def draining(account, now):
    # ruleid: week-only-worker-caps
    resets = (account.get("five_resets_at"), account.get("week_resets_at"))
    if quota_freshness.stale(account.get("observed_at"), resets, now):
        return False
    # ruleid: week-only-worker-caps
    return account["five_left"] <= 5 or account["week_left"] <= 10


def _drain_on_the_week_window(week):
    # ok: week-only-worker-caps
    return quota_state.draining(week)


def _drain_freshness_on_the_week_reset(account, now):
    # ok: week-only-worker-caps
    return quota_freshness.stale(account.get("observed_at"), (account.get("week_resets_at"),), now)


def _worker_cap_on_the_week(week, environ):
    from scripts import session_bands

    # ok: week-only-worker-caps
    return session_bands.worker_cap(week, environ)


def _account_cap_on_the_week(week):
    from scripts import session_bands

    # ok: week-only-worker-caps
    return session_bands.week_cap(week)


def _margin_from_both_windows(status, five_hour, seven_day):
    # ruleid: week-only-worker-caps
    return _state(status, five_hour, seven_day)


def _snapshot_margin_from_both_windows(five, week):
    # ruleid: week-only-worker-caps
    return balancer._state("allowed", five, week)


def _margin_from_the_week(status, seven_day, fable):
    # ok: week-only-worker-caps
    return _state(status, seven_day, fable)


def _snapshot_margin_from_the_week(week):
    # ok: week-only-worker-caps
    return balancer._state("allowed", week)


def rank_results(results, include_fable=False):
    # ruleid: week-only-worker-caps
    return sorted(results, key=lambda result: (-_metric(result.margin), -_metric(result.five_hour.remaining)))


def _master_pick_on_five_hours(results):
    # ruleid: week-only-worker-caps
    return max(results, key=lambda result: result.five_hour.remaining)


def _master_pick_on_the_week(results):
    # ok: week-only-worker-caps
    return max(results, key=lambda result: result.seven_day.remaining)


def _shown_five_hour_window(result):
    # ok: week-only-worker-caps
    return _percent(result.five_hour.remaining)


def _ordered(rows):
    # ruleid: week-only-worker-caps
    return sorted(rows, key=lambda row: -(row.five_hour_left or 0))


def _ordered_on_the_week(rows):
    # ok: week-only-worker-caps
    return sorted(rows, key=lambda row: -(row.routing_left or 0))
