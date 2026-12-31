"""Live check that a refused close names the green run it looked at and the source archive or test report of it that was
not read, asked of the installed judge with GitHub answered from memory."""

import logging
import subprocess
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close
from scripts.feature_checks.source_answer_kept import REPO
from scripts.feature_checks.tests_only_close import LANDED, RUN, SUMMED, TASK, TEST

HELPER = "tests/probe_helper.py"


def named() -> bool:
    """Whether a helper behind an unread archive and a test behind an unread report are each refused with that cause."""
    archive, report = refused(HELPER, "/tarball/"), refused(TEST, "/zip")
    run = f"run {RUN['id']}: "
    return (
        all(run in answer and "time was up" in answer for answer in (archive, report))
        and "source archive was not read" in archive
        and "test report was not read" in report
    )


def refused(changed: str, stalled: str) -> str:
    """The answer to the close of a landing of the changed file when each download of the stalled kind times out."""
    from scripts.swarm import github_reads, merge_queue, store, tests_only_proof

    def read(path: str) -> Any:
        return tests_only_close.github(path, changed, SUMMED)

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        if stalled in path:
            raise subprocess.TimeoutExpired("gh", 30)
        if "/tarball/" in path:
            return tests_only_close.archive({TEST: "def test_probe():\n    pass\n"})
        return tests_only_close.report()

    task = {"id": TASK, "pr_url": f"https://github.com/{REPO}/commit/{LANDED}"}
    log = logging.getLogger(tests_only_proof.__name__)
    with (
        patch.object(store, "shared_client", return_value=None),
        patch.object(github_reads, "job_log", lambda endpoint, fetch: tests_only_close.RAN),
        patch.object(merge_queue.GitHubSourceControl, "download", download),
        patch.object(log, "disabled", True),
    ):
        return str(tests_only_proof.require(task, read))
