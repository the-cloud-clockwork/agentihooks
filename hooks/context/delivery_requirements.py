"""Delivery requirements summary, shown at every agent start and at the end of agentihooks init.

The summary names the small delivery floor (AGENTIHOOKS_DELIVERY_MIN_FILES) and the changed file cap
(AGENTIHOOKS_CODEREVIEW_FILELIMIT) of one delivery, that it goes straight to dev without a pull request, that a change
is never split and a delivery above the cap goes whole to the master, and the rule that agents deliver or offer the
source root fix, never an unasked workaround.
"""


def render(limit: int, floor: int) -> str:
    return (
        "Delivery requirements: related work goes to dev, no pull request, "
        f"from AGENTIHOOKS_DELIVERY_MIN_FILES ({floor}) to AGENTIHOOKS_CODEREVIEW_FILELIMIT ({limit}) changed files "
        "without padding, never split. Fold siblings before claim with fenced ownership. "
        "Small deliveries need checked isolation or outage evidence. "
        "Above the cap, send the master the count. Deliver the source root fix."
    )


def summary() -> str:
    """The summary for the code review file limit configured now."""
    from hooks import config

    return render(config.CODEREVIEW_FILELIMIT, config.DELIVERY_MIN_FILES)


def inject_on_session_start() -> None:
    """Hand the summary to the session start context of every agent, ranked with the enforcements."""
    from hooks.common import inject_context

    inject_context(summary(), kind="enforcement")
