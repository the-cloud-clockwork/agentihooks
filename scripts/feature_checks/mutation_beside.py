"""Live check that the mutation jobs of a dev gate stand beside a release, asked of the installed code over made up runs."""

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch


def released() -> bool:
    """Whether a dev gate run red by mutation jobs alone counts as passed and files no task, and one with any other red
    job still counts as red."""
    from scripts.swarm import dev_red, github_reads
    from scripts.swarm import promotion_watch as watch

    def judged(*red: str) -> tuple[bool, list[str]]:
        with patch.object(github_reads, "rest", return_value=SimpleNamespace(stdout="\n".join(red))):
            green = dev_red.passed("/repo", {"id": 900, "conclusion": "failure"})
        return green, cast(Any, watch).failed_jobs([{"name": name, "conclusion": "failure"} for name in red])

    shard, unit, gate = "mutation-shard (3)", "unit (3.12, 1)", dev_red.GATE
    return judged(shard, "mutation", gate) == (True, []) and judged(shard, unit, gate) == (False, [unit])
