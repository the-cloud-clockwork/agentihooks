"""Delivery requirements summary, shown at every agent start and at the end of agentihooks init.

The summary names the small delivery floor (AGENTIHOOKS_DELIVERY_MIN_FILES) and the code review file limit
(AGENTIHOOKS_CODEREVIEW_FILELIMIT), sends a delivery above the limit to the master whole, and keeps the rule that agents
deliver or offer the source root fix, never an unasked workaround.
"""


def render(limit: int, floor: int) -> str:
    return (
        "Delivery requirements: one complete pull request for related work, "
        f"from AGENTIHOOKS_DELIVERY_MIN_FILES={floor} to AGENTIHOOKS_CODEREVIEW_FILELIMIT={limit} changed files "
        "without padding. Fold open and in flight siblings before claim with fenced ownership. "
        "Small deliveries require checked isolation or outage evidence. "
        "Above the cap, send the measured count to the master. Deliver the source root fix."
    )


def summary() -> str:
    """The summary for the code review file limit configured now."""
    from hooks import config

    return render(config.CODEREVIEW_FILELIMIT, config.DELIVERY_MIN_FILES)


def inject_on_session_start() -> None:
    """Hand the summary to the session start context of every agent, ranked with the enforcements."""
    from hooks.common import inject_context

    inject_context(summary(), kind="enforcement")
