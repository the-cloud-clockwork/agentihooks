"""Live check that a close counts a changed helper below tests as run when a test file that imports it ran green, and
still asks a changed test file for its own run, asked of the installed judge with GitHub answered from memory."""

import logging
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close
from scripts.feature_checks.source_answer_kept import REPO
from scripts.feature_checks.tests_only_close import LANDED, SUMMED, TASK, TEST

HELPER, OTHER = "tests/probe_helper.py", "tests/test_other.py"
ALONE = "def test_probe():\n    pass\n"
FILES = {HELPER: "VALUE = 1\n", OTHER: "VALUE = 1\n\n\ndef test_other():\n    pass\n"}


def counted() -> bool:
    """Whether the helper closes on the run of its importer alone, and the other test file on no run but its own."""
    helper, other = f"from tests import probe_helper\n\n\n{ALONE}", f"from tests.test_other import VALUE\n\n\n{ALONE}"
    unused, unrun = answered(HELPER, ALONE), answered(OTHER, other)
    return answered(HELPER, helper) == "" and HELPER in unused and OTHER in unrun


def answered(changed: str, ran: str) -> str:
    """The answer to the close of a landing of the changed file, when the one green run executed a test file that
    reads so."""
    from scripts.swarm import github_reads, merge_queue, store, tests_only_proof

    def read(path: str) -> Any:
        return tests_only_close.github(path, changed, SUMMED)

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        if "/tarball/" in path:
            return tests_only_close.archive({**FILES, TEST: ran})
        return tests_only_close.report()

    task = {"id": TASK, "pr_url": f"https://github.com/{REPO}/commit/{LANDED}"}
    with (
        patch.object(store, "shared_client", return_value=None),
        patch.object(github_reads, "job_log", return_value=tests_only_close.RAN),
        patch.object(merge_queue.GitHubSourceControl, "download", download),
        patch.object(logging.getLogger(tests_only_proof.__name__), "disabled", True),
    ):
        return str(tests_only_proof.require(task, read))
