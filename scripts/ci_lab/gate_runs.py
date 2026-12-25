"""The commit a gate run of dev grades: the one its title names, or its own when it names none. A run starts on the tip of
dev, so the check that names its head does not say which commit the gate grades."""

import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from scripts.ci_gate_dispatch import graded_head
from scripts.ci_lab.manifests import Actions
from scripts.ci_lab.webhooks import HeadEvent, gate_heads

DISPATCHED = "workflow_dispatch"
GITHUB = "https://github.com/"
RUN = re.compile(r"/actions/runs/([0-9]+)/")


def heads(delivery: Mapping[str, Any], actor: str) -> list[HeadEvent]:
    """Return the gate head a recorded completed check names, on the commit the title of its dispatched run names. A
    check recorded without a link to its run keeps its own head.

    Raises FetchUnanswered when GitHub does not answer the read of the run and FetchRefused when it refuses it."""
    found = gate_heads(delivery, actor)
    link = RUN.search(str(delivery["check_run"].get("details_url")))
    if not found or link is None:
        return found
    run = Actions(delivery["repository"]["html_url"].removeprefix(GITHUB)).json(f"actions/runs/{link[1]}")
    if run["event"] != DISPATCHED:
        return found
    return [replace(event, head=graded_head(run)) for event in found]
