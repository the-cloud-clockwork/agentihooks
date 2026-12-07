import os

from hooks.config import QUOTA_HANDOFF_5H_PCT, QUOTA_HANDOFF_WEEK_PCT
from scripts.routing import reservation


def _five_hour_handoff(five_used: float) -> bool:
    # ruleid: quota-handoff-reads-week-only
    return five_used >= QUOTA_HANDOFF_5H_PCT


def _five_hour_warning_setting() -> float:
    # ruleid: quota-handoff-reads-week-only
    return float(os.environ.get("AGENTIHOOKS_HANDOFF_WARN_5H_PCT", "95"))


def _master_five_hour_floor() -> float:
    # ruleid: quota-handoff-reads-week-only
    return 100 - reservation.master_five_floor()


def _five_hour_target_filter(candidate: object, limit: float) -> bool:
    # ruleid: quota-handoff-reads-week-only
    return candidate.five_used < limit


def _week_handoff(week_used: float) -> bool:
    # ok: quota-handoff-reads-week-only
    return week_used >= QUOTA_HANDOFF_WEEK_PCT
