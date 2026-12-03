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


def _worker_cap_through_its_module(five, week, environ):
    from scripts import session_bands

    # ok: worker-cap-exhaustion
    return session_bands.worker_cap(five, week, environ)


def _account_capped_at_a_fixed_band():
    # ruleid: no-account-session-cap
    return session_bands.TOP_BAND


def _account_open_until_exhausted(five, week):
    from scripts import session_bands

    # ok: no-account-session-cap
    return session_bands.cap(five, week)
