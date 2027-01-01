"""Live check that the search for the proof run of a landing that changed only tests goes on, try after try, from the
run reports it has read when GitHub is slow, asked of the installed judge with GitHub and the store answered from
memory."""

import base64
import io
import json
import logging
import zipfile
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close
from scripts.feature_checks.close_search_bounded import timed
from scripts.feature_checks.source_answer_kept import REPO, Memory
from scripts.feature_checks.tests_only_close import LANDED, RAN, REPORT, RUN, SUMMED, TASK, TEST

READ_S, ARCHIVE_S = 1.5, 25.0
SOURCE = "def test_probe():\n    pass\n"
FILLER = "".join(sha256(str(number).encode()).hexdigest() for number in range(200))
NEWEST = 400
AGAIN = "run the same command again"
RUNS = [{**RUN, "id": number, "head_sha": f"{number:040x}"} for number in range(NEWEST, NEWEST - 20, -1)]


@dataclass
class Search:
    """Twenty green proof runs of which only the newest, the one with the most reports, selected the changed test. Each
    read takes READ_S, a source archive ARCHIVE_S."""

    log: str = RAN
    expired: bool = False
    broken: bool = False
    unlisted: bool = False
    landed: tuple[str, ...] = (TEST,)
    clock: list[float] = field(default_factory=lambda: [0.0])
    store: Memory = field(default_factory=Memory)
    asked: list[str] = field(default_factory=list[str])

    def read(self, path: str) -> Any:
        self.clock[0] += READ_S
        self.asked.append(path)
        if "/actions/workflows/proofs.yml/" in path:
            return {"workflow_runs": [] if "head_sha=" in path else RUNS}
        if "/compare/" in path:
            return {"status": "ahead"}
        if "/jobs?" in path:
            return {"jobs": [{"id": 8, "name": "tests leg 1", "conclusion": "success"}]}
        if path.startswith(f"repos/{REPO}/commits/{LANDED}?"):
            return {"files": [{"filename": name} for name in self.landed]}
        if f"/contents/{TEST}?" in path:
            return {"content": base64.b64encode(SOURCE.encode()).decode()}
        if "/artifacts?" in path and self.unlisted:
            return {"artifacts": []}
        if "/artifacts?" in path:
            number = int(path.split("/runs/")[1].split("/")[0])
            return {
                "artifacts": [
                    {"id": number * 10 + leg, "name": f"proof-reports-leg-{leg}-attempt-1", "expired": self.expired}
                    for leg in ((1, 2) if number == NEWEST else (1,))
                ]
            }
        return tests_only_close.github(path, TEST, SUMMED)

    def download(self, path: str, deadline: Any) -> bytes:
        deadline.live()
        self.asked.append(path)
        self.clock[0] += ARCHIVE_S if "/tarball/" in path else READ_S
        deadline.live()
        if "/tarball/" in path:
            return tests_only_close.archive({TEST: SOURCE, "data.txt": FILLER})
        if self.broken:
            return b"no report"
        number, leg = divmod(int(path.split("/artifacts/")[1].split("/")[0]), 10)
        paths = [TEST] if number == NEWEST else ["tests/test_other.py"]
        packed = io.BytesIO()
        with zipfile.ZipFile(packed, "w") as archive:
            archive.writestr(f"focused-leg-{leg}.json", json.dumps({**REPORT, "leg": leg, "paths": paths}))
        return packed.getvalue()

    def close(self) -> str:
        """The answer to one try of the close."""
        from scripts.swarm import github_reads, merge_queue, store, tests_only_proof

        def download(reader: Any, path: str, *, deadline: Any) -> bytes:
            return self.download(path, deadline)

        task = {"id": TASK, "pr_url": f"https://github.com/{REPO}/commit/{LANDED}"}
        with (
            patch.object(store, "shared_client", return_value=self.store),
            patch.object(github_reads, "job_log", return_value=self.log),
            patch.object(tests_only_proof, "Deadline", timed(self.clock)),
            patch.object(merge_queue.GitHubSourceControl, "download", download),
            patch.object(logging.getLogger(tests_only_proof.__name__), "disabled", True),
        ):
            return str(tests_only_proof.require(task, self.read))


def holds() -> bool:
    """Whether a close whose first try ran out of time in the search closes on the second, and one whose tests no run
    executed is refused on the second for that reason, without a source archive and not for want of time."""
    shown, unproven = Search(), Search(log="")
    first, second = shown.close(), shown.close()
    unproven.close()
    refused = unproven.close()
    told = TEST in refused and AGAIN not in refused
    return AGAIN in first and second == "" and told and not any("/tarball/" in path for path in unproven.asked)
