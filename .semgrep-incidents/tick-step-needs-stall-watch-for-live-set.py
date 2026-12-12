from collections.abc import Callable
from typing import Any

from scripts.tick.steps import CallStep, hook_domains, pass_domains
from scripts.tick.steps.host import held

Get = Callable[[str], Any]
VIEWED = frozenset({"tick view"})


def _watch(tick: Any, get: Get) -> Any:
    return tick.skip_refused(tick.overrun_pass, get("box")["live"])


STEPS = (
    # ruleid: tick-step-needs-stall-watch-for-live-set
    CallStep("overrun pass", "wrapper events", held(_watch), frozenset({"stall watch"}), pass_domains("live")),
    # ruleid: tick-step-needs-stall-watch-for-live-set
    CallStep("master loop", "events", held(_watch), needs=frozenset({"stall watch"}), reads=pass_domains("live")),
    # ruleid: tick-step-needs-stall-watch-for-live-set
    CallStep(
        "master loop", "events", held(_watch), reads=pass_domains("agents", "live"), needs=frozenset({"stall watch"})
    ),
    # ruleid: tick-step-needs-stall-watch-for-live-set
    CallStep(
        "late watch", "events", held(_watch), VIEWED | {"stall watch"}, pass_domains("live") | hook_domains("doc")
    ),
    # ok: tick-step-needs-stall-watch-for-live-set
    CallStep("overrun pass", "wrapper events", held(_watch), frozenset({"live agents"}), pass_domains("live")),
    # ok: tick-step-needs-stall-watch-for-live-set
    CallStep("master loop", "events", held(_watch), needs=frozenset({"live agents"}), reads=pass_domains("live")),
    # ok: tick-step-needs-stall-watch-for-live-set
    CallStep("stall watch", "wrapper events", held(_watch), VIEWED | {"live agents"}, pass_domains("live", "view")),
    # ok: tick-step-needs-stall-watch-for-live-set
    CallStep("stall report", "wrapper events", held(_watch), frozenset({"stall watch"}), pass_domains("view")),
)
