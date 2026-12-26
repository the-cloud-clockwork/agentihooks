"""Live check that the CI lab grades the head of a release gate run against the base of that run and that the agreement
report counts no other verdict, asked of the installed code over one made up head."""

from typing import TYPE_CHECKING, Any
from unittest.mock import MagicMock, patch

from scripts.feature_checks import lab_graded_commit

if TYPE_CHECKING:
    from scripts.ci_lab.webhooks import HeadEvent

REPO = "https://github.com/probe/probe"
HEAD, PROMOTED, PUSHED = "a" * 40, "b" * 40, "c" * 40
MAIN = f"Promote green dev to main\n\nGraded dev revision: {PROMOTED}\n"


def _gate_base(repo: str, head: str, named: str) -> str:
    """The base the installed scheduler reads for a gate head where main names the promoted revision."""
    from scripts.ci_lab import scheduler

    mirrored: Any = MagicMock()
    mirrored._git.return_value = MAIN
    return scheduler.MirrorExpander.gate_base(mirrored, repo, head, named)


def _based(event: "HeadEvent") -> str | None:
    """The base the lab grades the head of an event against."""
    from scripts.ci_lab import head_bases, intake

    bases: Any = MagicMock()
    bases.gate_base = _gate_base
    request = head_bases.resolved(intake.request_from(event), bases, [])
    return request.base if request else None


def _graded(event: str, base: str) -> str | None:
    """The base the lab grades a head of the event against, where the event names the base given."""
    from scripts.ci_lab import webhooks

    return _based(webhooks.HeadEvent(event, REPO, HEAD, base, "probe", "completed"))


def _titled(since: str) -> str | None:
    """The base the lab grades the head of a gate run against whose title names what it runs since."""
    from scripts.ci_lab import gate_runs, scheduler, webhooks

    consumer: Any = MagicMock()
    consumer.fetch.return_value = [MagicMock(event=lab_graded_commit.event(webhooks.GATE_JOB))]
    with patch.object(gate_runs, "Actions") as actions:
        run = {**lab_graded_commit.RUN, "display_title": f"Tests of {HEAD} since {since}"}
        actions.return_value.json.return_value = run
        [head] = scheduler.BusInbox(consumer).heads()
    return _based(head.event)


def followed() -> bool:
    """Whether a gate head grades against the base its run names though main names another, and against the one main
    names when the run names no commit."""
    return _titled(PUSHED) == PUSHED and _titled("origin/dev") == PROMOTED


def _counted(summary: str | None) -> bool:
    """Whether the agreement report counts a lab check with the summary on a gate run since the promoted revision."""
    from scripts.ci_lab import shadow_report

    run: dict[str, Any] = {"display_title": f"Tests since {PROMOTED}"}
    return shadow_report.gate_checks(run)({"output": {"summary": summary}})


def matched() -> bool:
    """Whether a gate head grades against the promoted revision while a push keeps its own base, and only a verdict on
    the promoted revision counts, not one on another base or on none."""
    own, other = (_counted(f"1 units of lint on {HEAD} against {base}") for base in (PROMOTED, PUSHED))
    return (
        _graded("gate", "") == PROMOTED
        and _graded("push", PUSHED) == PUSHED
        and own
        and not other
        and not _counted(None)
    )
