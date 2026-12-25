"""Live check that the CI lab grades the head of a release gate run against the base of that run and that the agreement
report counts no other verdict, asked of the installed code over one made up head."""

from typing import Any
from unittest.mock import MagicMock

REPO = "https://github.com/probe/probe"
HEAD, PROMOTED, PUSHED = "a" * 40, "b" * 40, "c" * 40
MAIN = f"Promote green dev to main\n\nGraded dev revision: {PROMOTED}\n"


class _Repository:
    """The made up repository, whose main names the promoted revision; the installed scheduler reads it."""

    def merge_base(self, repo: str, head: str) -> str:
        return PUSHED

    def gate_base(self, repo: str, head: str) -> str:
        from scripts.ci_lab import scheduler

        mirrored: Any = MagicMock(**{"_git.return_value": MAIN})
        return scheduler.MirrorExpander.gate_base(mirrored, repo, head)


def _graded(event: str) -> str | None:
    """The base the lab grades a head of the event against, where the event names the push before it."""
    from scripts.ci_lab import head_bases, intake, webhooks

    asked = intake.request_from(webhooks.HeadEvent(event, REPO, HEAD, PUSHED, "probe", "completed"))
    request = head_bases.resolved(asked, _Repository(), [])
    return request.base if request else None


def _counted(summary: str | None) -> bool:
    """Whether the agreement report counts a lab check with the summary on a gate run since the promoted revision."""
    from scripts.ci_lab import shadow_report

    run: dict[str, Any] = {"display_title": f"Tests since {PROMOTED}"}
    return shadow_report.gate_checks(run)({"output": {"summary": summary}})


def matched() -> bool:
    """Whether a gate head grades against the promoted revision while a push keeps its own base, and only a verdict on
    the promoted revision counts, not one on another base or on none."""
    own, other = (_counted(f"1 units of lint on {HEAD} against {base}") for base in (PROMOTED, PUSHED))
    return _graded("gate") == PROMOTED and _graded("push") == PUSHED and own and not other and not _counted(None)
