from collections.abc import Callable
from typing import Any

from scripts.tick.steps import CallStep, pass_domains
from scripts.tick.steps.host import held

Get = Callable[[str], Any]
VIEWED = frozenset({"tick view"})
LIVE = pass_domains("live")


def _watch(tick: Any, get: Get) -> Any:
    return tick.skip_refused(tick.overrun_pass, get("box")["live"])


STEPS = (
    # ruleid: tick-step-needs-stall-watch-for-live-set
    CallStep("overrun pass", "wrapper events", held(_watch), frozenset({"stall watch"}), LIVE),
    # ruleid: tick-step-needs-stall-watch-for-live-set
    CallStep("master loop", "wrapper events", held(_watch), needs=frozenset({"stall watch"}), reads=LIVE),
    # ruleid: tick-step-needs-stall-watch-for-live-set
    CallStep("late watch", "wrapper events", held(_watch), VIEWED | {"stall watch"}, LIVE),
    # ok: tick-step-needs-stall-watch-for-live-set
    CallStep("overrun pass", "wrapper events", held(_watch), frozenset({"live agents"}), LIVE),
    # ok: tick-step-needs-stall-watch-for-live-set
    CallStep("master loop", "wrapper events", held(_watch), needs=frozenset({"live agents"}), reads=LIVE),
    # ok: tick-step-needs-stall-watch-for-live-set
    CallStep("stall watch", "wrapper events", held(_watch), VIEWED | {"live agents"}, LIVE),
)
