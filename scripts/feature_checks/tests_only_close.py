"""Live check that a fix whose landing changed only tests closes on its commit and a green repeat run, and that a
landing of runtime code waits for a registered check, asked of the installed close with GitHub answered from memory."""

import io
import json
import tarfile
import zipfile
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch

SLUG = TASK = "probe"
LANDED, SHARED, LATER = "a" * 40, "b" * 40, "c" * 40
TEST, CI_ONLY, RUNTIME = "tests/test_probe.py", "ci/check.py", "runtime.py"
RAN = f"[gw0] [100%] PASSED {TEST}::test_probe\n"
SUMMED = 'SUM = "ci/check.py.sha256"\n'
COMPUTED = "import importlib\n\n\ndef load(name):\n    return importlib.import_module(f'ci.{name}')\n"
COMMITS = [
    {"sha": LANDED, "commit": {"message": f"Repair, task {TASK}, refs #42"}},
    {"sha": SHARED, "commit": {"message": "Other work on the same issue, refs #42"}},
]
RUN = {
    "id": 7,
    "head_sha": LATER,
    "head_branch": "dev",
    "event": "workflow_dispatch",
    "status": "completed",
    "conclusion": "success",
    "run_attempt": 1,
    "created_at": "2026-12-28T00:00:00Z",
}
REPORT = {"leg": 1, "attempt": 1, "paths": [TEST], "items": 1, "counts": {"passed": 1}}
CONSUMERS: dict[str, Any] = {"units": [], "tests": {f"{TEST}::test_probe": {"units": [], "files": [CI_ONLY]}}}


def reads() -> bool:
    """Whether tests alone, and a source only CI runs, close on a run that executed the tests and on no other run, and
    a runtime file, or that source once a runtime module computes its name, asks for a registered check."""
    from scripts.swarm import fresh_proof

    closed = [refusal(TEST), refusal(CI_ONLY)]
    unproven = refusal(TEST, log="")
    held = [refusal(RUNTIME), refusal(CI_ONLY, COMPUTED)]
    unnamed = all(fresh_proof.NAMELESS in refusal for refusal in held)
    return closed == ["", ""] and unnamed and bool(unproven) and fresh_proof.NAMELESS not in unproven


def refusal(changed: str, runtime: str = SUMMED, log: str = RAN) -> str:
    """Why the close of a fix that landed the changed file is refused, empty when it closes."""
    from scripts import ci_test_plan
    from scripts.swarm import fresh_proof, github_reads, merge_queue, store
    from scripts.swarm_ledger import ledger_tasks

    def read(path: str) -> Any:
        return github(path, changed, runtime)

    def kept(endpoint: str, fetch: Callable[[], str]) -> str:
        return log if endpoint.endswith("/logs") else fetch()

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return archive(sources(runtime)) if "/tarball/" in path else _report()

    task = {"id": TASK, "change": "fix", "issue_url": "https://github.com/o/r/issues/42"}
    fields = {"state": "done", "pr_url": f"https://github.com/o/r/commit/{LANDED}"}
    with (
        patch.object(store, "connect", return_value=MagicMock()),
        patch.object(store, "shared_client", return_value=None),
        patch.object(fresh_proof, "_unloaded", return_value=False),
        patch.object(fresh_proof, "_read", read),
        patch.object(ci_test_plan, "find_record", return_value=("record", CONSUMERS)),
        patch.object(github_reads, "job_log", kept),
        patch.object(merge_queue.GitHubSourceControl, "download", download),
    ):
        write = {"op": "task_update", "item": f"tasks/{TASK}", "fields": fields}
        with fresh_proof.landings_kept(ledger_tasks.ask_checks(SLUG, {"tasks": [task]}, [write])):
            return ledger_tasks.fresh_refusal(SLUG, {**task, **fields})


def archive(files: dict[str, str]) -> bytes:
    """The files of a commit packed as GitHub packs them, below one folder."""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as content:  # NOSONAR
        for name, text in files.items():
            entry = tarfile.TarInfo(f"o-r-probe/{name}")
            entry.size = len(text.encode())
            content.addfile(entry, io.BytesIO(text.encode()))
    return packed.getvalue()


def sources(runtime: str) -> dict[str, str]:
    """The made up repository: one script a workflow starts and one module the package starts."""
    return {
        "pyproject.toml": '[project.scripts]\nprobe = "runtime:load"\n',
        ".github/workflows/check.yml": "on: push\njobs: {check: {steps: [{run: python ci/check.py}]}}\n",
        CI_ONLY: "",
        RUNTIME: runtime,
    }


def _report() -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("focused-leg-1.json", json.dumps(REPORT))
    return packed.getvalue()


def github(path: str, changed: str, runtime: str) -> Any:
    """The made up answer of GitHub to one read; a read this check does not know fails it."""
    answers: dict[str, Any] = {
        f"commits/{LANDED}?": {"files": [{"filename": changed}]},
        f"commits/{SHARED}?": {"files": [{"filename": RUNTIME}]},
        "commits?": COMMITS,
        "issues/42": {"created_at": "2026-12-27T00:00:00Z"},
        "git/trees/": {
            "truncated": False,
            "tree": [{"path": name, "type": "blob", "sha": name} for name in sources(runtime)],
        },
        "actions/workflows/check.yml/runs?": {"workflow_runs": []},
        "actions/workflows/dev-push.yml/runs?": {"workflow_runs": []},
        "actions/workflows/proofs.yml/runs?": {"workflow_runs": [RUN]},
        f"compare/{LANDED}...{LATER}": {"status": "ahead"},
        "actions/runs/7/artifacts?per_page=100&page=1": {
            "artifacts": [{"id": 9, "name": "proof-reports-leg-1-attempt-1"}]
        },
        "actions/runs/7/attempts/1/jobs?": {"jobs": [{"id": 8, "name": "tests leg 1", "conclusion": "success"}]},
    }
    asked = path.removeprefix("repos/o/r/")
    return next(answer for start, answer in answers.items() if asked.startswith(start))
