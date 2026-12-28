"""Live check that the CI lab hands a finished check back until a rate limit of GitHub is over and ends one GitHub
refuses for any other reason, asked of the installed code over made up answers."""

import time
from collections.abc import Mapping
from typing import Any
from unittest.mock import MagicMock, patch

WAIT_S = 1800
SPENT = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(time.time()) + WAIT_S)}


def _read(headers: Mapping[str, str]) -> tuple[Any, int]:
    """Return the delivery of one check and the requests sent, after two passes over a GitHub that answers 403."""
    from scripts.ci_lab import gate_runs, manifests, scheduler, webhooks
    from scripts.feature_checks import lab_graded_commit

    delivery: Any = MagicMock(event=lab_graded_commit.event(webhooks.GATE_JOB), attempt=1)
    consumer: Any = MagicMock()
    consumer.fetch.return_value = [delivery]
    refused = MagicMock(status_code=403, headers=dict(headers), text="")

    def reader(repo: str) -> manifests.Actions:
        return manifests.Actions(repo, MagicMock())

    with (
        patch.object(gate_runs, "Actions", reader),
        patch.object(manifests.requests, "get", return_value=refused) as get,
    ):
        inbox = scheduler.BusInbox(consumer)
        if inbox.heads() or inbox.heads():
            return MagicMock(), 0
    return delivery, get.call_count


def waits() -> bool:
    """Whether a check refused for a used up allowance waits for its reset with one request, and a plain refusal ends
    its check."""
    limited, asked = _read(SPENT)
    ended, _ = _read({})
    delays = [call.args[0] for call in limited.nak.call_args_list]
    waited = len(delays) == 2 and all(0 < delay <= (WAIT_S + 2) * 1000 for delay in delays)
    return waited and asked == 1 and not limited.term.called and ended.term.called and not ended.nak.called
