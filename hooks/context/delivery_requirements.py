"""Delivery requirements summary, shown at every agent start and at the end of agentihooks init.

The summary names the code review file limit (AGENTIHOOKS_CODEREVIEW_FILELIMIT) above which one change may be split in
two pull requests, and the rule that agents deliver or offer the source root fix, never an unasked workaround.
"""


def render(limit: int) -> str:
    cap = "twenty" if limit == 20 else str(limit)
    return (
        f"Delivery requirements: one complete pull request for related work, ten to {cap} changed files without padding. "
        "Fold open and in flight siblings before claim with fenced ownership. "
        "Small deliveries require checked isolation or outage evidence. "
        "Split above the cap or across repositories at recorded boundaries. Deliver the source root fix."
    )


def summary() -> str:
    """The summary for the code review file limit configured now."""
    from hooks import config

    return render(config.CODEREVIEW_FILELIMIT)


def inject_on_session_start() -> None:
    """Hand the summary to the session start context of every agent, ranked with the enforcements."""
    from hooks.common import inject_context

    inject_context(summary(), kind="enforcement")
