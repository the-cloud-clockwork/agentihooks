"""Live check that Claude accounts rank by their week alone, asked of the installed balancer with made up readings."""

import json


def ordered() -> bool:
    """Whether an account with 99% of its five hour window and 20% of its week used ranks before one at 0% and 60%,
    two of the same week by name, then a spent week, one the provider refuses and one with no week reading; and
    whether a forced master start takes the first."""
    from scripts import claude_quota_balancer as balancer

    def probe(account: str, five_used: float, week_used: float | None, status: str = "allowed") -> balancer.ProbeResult:
        windows = {"five_hour": {"utilization": five_used}}
        if week_used is not None:
            windows["seven_day"] = {"utilization": week_used}
        info = {"status": status, "unifiedWindows": windows}
        return balancer.parse_probe(account, json.dumps({"type": "rate_limit_event", "rate_limit_info": info}), 1)

    found = [
        probe("noweek", 0.0, None),
        probe("refused", 0.0, 0.10, "rejected"),
        probe("spentweek", 0.0, 1.0),
        probe("sameweek", 0.0, 0.60),
        probe("busyfive", 0.50, 0.60),
        probe("spentfive", 0.99, 0.20),
    ]
    ranked = [result.account for result in balancer.rank_results(found)]
    environ = {f"{balancer.TOKEN_PREFIX}{result.account}": result.account for result in found}
    forced = balancer.forced_credential(environ, balancer.RoutingError("refused", found), [])
    order = ["spentfive", "busyfive", "sameweek", "spentweek", "refused", "noweek"]
    return ranked == order and forced.account == "spentfive"
