"""The commit a gate run of dev grades: the one its title names, or its own when it names none. A run starts on the tip of
dev, so the check that names its head does not say which commit the gate grades."""

import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from scripts.ci_gate_dispatch import graded_head, named_base
from scripts.ci_lab.manifests import Actions, FetchLimited, FetchUnanswered
from scripts.ci_lab.pass_times import step

DISPATCHED = "workflow_dispatch"
GITHUB = "https://github.com/"
RUN = re.compile(r"/actions/runs/([0-9]+)/")
RUNS = 1024


class Runs:
    """The commits the runs of recorded checks graded and their bases, each run read from GitHub once. A run GitHub
    did not answer for is not asked for again until `retry`, so its other checks do not wait for a timeout each. After
    a rate limit no run of any repository is asked for until it is over, since they share one allowance."""

    def __init__(self) -> None:
        self.unanswered: dict[tuple[str, str], str] = {}
        self.limited: FetchLimited | None = None
        self.commits = lru_cache(RUNS)(self._commits)

    def retry(self) -> None:
        """Ask GitHub again for the runs it did not answer for."""
        self.unanswered.clear()

    @step("graded")
    def graded(self, delivery: Mapping[str, Any]) -> Mapping[str, Any]:
        """Return a recorded completed check on the commit the title of its dispatched run names, with the base that
        title names as `base_sha`. A check of any other run, or recorded without a link to its run, keeps its own head
        and names no base.

        Raises FetchUnanswered when GitHub does not answer the read of the run and FetchRefused when it refuses it."""
        check = delivery["check_run"]
        link = RUN.search(str(check["details_url"])) if "details_url" in check else None
        if link is None:
            return delivery
        named, base = self.commits(delivery["repository"]["html_url"].removeprefix(GITHUB), link[1])
        return {**delivery, "check_run": {**check, "head_sha": named or check["head_sha"], "base_sha": base}}

    def _commits(self, repo: str, number: str) -> tuple[str, str]:
        """Return the commit a dispatched run grades and the base its title names, both empty for a run of any other
        event."""
        if self.limited is not None:
            self.limited.hold()
        if reason := self.unanswered.get((repo, number)):
            raise FetchUnanswered(reason)
        try:
            run = Actions(repo).json(f"actions/runs/{number}")
        except FetchLimited as error:
            self.limited = error
            raise
        except FetchUnanswered as error:
            self.unanswered[repo, number] = str(error)
            raise
        return (graded_head(run), named_base(run)) if run["event"] == DISPATCHED else ("", "")
