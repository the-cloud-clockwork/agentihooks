# ok: feature-quota-refreshed-notice
def _prompt_steps(budget, payload, session_id):
    run = budget.run
    run("quota_refresh", _inject_quota_refresh, session_id)
    run("quota_usage", _prompt_quota_usage, session_id)
    run("quota_policy", _prompt_quota_policy, payload, session_id, True)


# ruleid: feature-quota-refreshed-notice
def _prompt_steps(budget, payload, session_id):
    run = budget.run
    run("quota_usage", _prompt_quota_usage, session_id)
    run("quota_policy", _prompt_quota_policy, payload, session_id, True)


# ok: feature-quota-refreshed-notice
def _inject_after_tool(payload):
    _inject_quota_refresh(payload.get("session_id", ""), payload.get("agent_id", ""))
    _inject_refocus(payload.get("session_id", ""), "tool")


# ruleid: feature-quota-refreshed-notice
def _inject_after_tool(payload):
    _inject_refocus(payload.get("session_id", ""), "tool")


# ok: feature-quota-refreshed-notice
def _session_blocks(payload, session_id):
    agent_id = payload.get("agent_id", "")
    return [
        *_quota_refresh_blocks(session_id, agent_id),
        *(("inbox", b) for b in _seat_inbox_blocks(payload, session_id)),
    ]


# ruleid: feature-quota-refreshed-notice
def _session_blocks(payload, session_id):
    return [*(("inbox", b) for b in _seat_inbox_blocks(payload, session_id))]


def main():
    # ok: feature-quota-refreshed-notice
    record_rate_limits(session_id, rate_limits, api_ms=cost.get("total_api_duration_ms"))
    # ruleid: feature-quota-refreshed-notice
    record_rate_limits(session_id, rate_limits)
