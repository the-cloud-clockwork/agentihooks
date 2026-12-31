"""Live check that the close of a landing that changed only a job file reads no run older than the landing and is
answered with its reason in time when GitHub is slow, asked of the installed judge with GitHub answered from memory."""

from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close
from scripts.feature_checks.source_answer_kept import REPO, Memory
from scripts.feature_checks.tests_only_close import CHANGED_JOB, LANDED, RUN, SUMMED, TASK, WORKFLOW
from scripts.tick.deadline import Deadline

READ_S = 1.0
RUNS = [{**RUN, "id": number, "head_sha": f"{number:040x}"} for number in range(400, 300, -1)]


def holds() -> bool:
    """Whether a green run older than the landing is not read and the job is still asked for, and a search through runs
    that skip the job ends inside the step of the close and says that GitHub was slow."""
    from scripts.swarm.close_steps import STEP_SECONDS

    older, reads, _ = searched("behind", "success")
    slow, _, took = searched("ahead", "skipped")
    return CHANGED_JOB in older and reads <= 1 and "run the same command again" in slow and took < STEP_SECONDS


def timed(clock: list[float]) -> type[Deadline]:
    """A deadline that runs on the one value of clock."""

    class Timed(Deadline):
        @classmethod
        def after(cls, seconds: float, **_: Any) -> Deadline:
            return Deadline(clock[0] + seconds, lambda: clock[0])

    return Timed


def searched(compared: str, ended: str) -> tuple[str, int, float]:
    """The answer to the close, the reads of runs it cost and the seconds it took, when every run of the workflow
    compares so with the landing, its job ended so and a read takes READ_S."""
    from scripts.swarm import merge_queue, store, tests_only_proof

    clock = [0.0]
    asked: list[str] = []

    def read(path: str) -> Any:
        clock[0] += READ_S
        if "/actions/workflows/check.yml/" in path:
            return {"workflow_runs": [] if "head_sha=" in path else RUNS}
        if "/compare/" in path or "/jobs?" in path:
            asked.append(path)
            return {"status": compared, "jobs": [{"name": "check", "conclusion": ended}]}
        return tests_only_close.github(path, WORKFLOW, SUMMED)

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return tests_only_close.archive(tests_only_close.sources(SUMMED))

    task = {"id": TASK, "pr_url": f"https://github.com/{REPO}/commit/{LANDED}"}
    with (
        patch.object(store, "shared_client", return_value=Memory()),
        patch.object(tests_only_proof, "Deadline", timed(clock)),
        patch.object(merge_queue.GitHubSourceControl, "download", download),
    ):
        return str(tests_only_proof.require(task, read)), len(asked), clock[0]
