"""Live check that Claude accounts rank by their week alone, asked of the installed balancer with made up readings."""

import json


def ordered() -> bool:
    """Whether an account with 99% of its five hour window and 20% of its week used ranks before one at 0% and 60%,
    then one the provider refuses, then one with no week reading."""
    from scripts import claude_quota_balancer as balancer

    def probe(account: str, five_used: float, week_used: float | None, status: str = "allowed") -> balancer.ProbeResult:
        windows = {"five_hour": {"utilization": five_used}}
        if week_used is not None:
            windows["seven_day"] = {"utilization": week_used}
        info = {"status": status, "unifiedWindows": windows}
        return balancer.parse_probe(account, json.dumps({"type": "rate_limit_event", "rate_limit_info": info}), 1)

    found = [
        probe("no-week", 0.0, None),
        probe("refused", 0.0, 0.10, "rejected"),
        probe("fresh-five", 0.0, 0.60),
        probe("spent-five", 0.99, 0.20),
    ]
    ranked = [result.account for result in balancer.rank_results(found)]
    return ranked == ["spent-five", "fresh-five", "refused", "no-week"]
