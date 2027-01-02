import io
import json
import subprocess
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks.close_search_bounded import timed
from scripts.feature_checks.support_record_found import LATE, GitHub, ended, refusal
from scripts.swarm import fresh_proof, github_reads, merge_queue
from scripts.swarm.store import SwarmError

SHA = "a" * 40
LATER = "b" * 40
OLD = "c" * 40
ROOT = "repos/o/r/"


@pytest.fixture
def proof(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {
        "files": [{"filename": "tests/swarm/test_example.py"}],
        "earlier": [],
        "history_pages": {},
        "job_name": "short / tests leg 1",
        "manifest": None,
        "run": {
            "id": 7,
            "created_at": "2026-12-27T06:00:00Z",
            "head_sha": SHA,
            "head_branch": "dev",
            "event": "push",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 2,
        },
        "record": {
            "leg": 1,
            "attempt": 2,
            "paths": ["tests/swarm/test_example.py"],
            "items": 3,
            "counts": {"passed": 3},
        },
        "comparison": "ahead",
        "expired": False,
        "log": "[gw0] [100%] PASSED tests/swarm/test_example.py::test_one\n",
        "reads": [],
        "downloads": [],
    }

    def read(path: str) -> Any:
        return _read(state, path)

    def download(self: Any, path: str, *, deadline: Any) -> bytes:
        state["downloads"].append(path)
        if path.endswith("/logs"):
            return state["log"].encode()
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as output:
            output.writestr("focused-leg-1.json", json.dumps(state["record"]))
        return archive.getvalue()

    def fetch(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        content = download(None, args[1], deadline=None)
        return subprocess.CompletedProcess(args, 0, content.decode() if options.get("text") else content)

    from scripts.swarm import tests_only_proof

    state["lookup"] = tests_only_proof._record
    monkeypatch.setattr(tests_only_proof, "_record", lambda *args: state["manifest"])
    monkeypatch.setattr(github_reads, "rest", fetch)
    state["job_log"] = github_reads.job_log
    monkeypatch.setattr(github_reads, "job_log", lambda endpoint, fetch: fetch())
    monkeypatch.setattr(fresh_proof, "_read", read)
    monkeypatch.setattr(fresh_proof, "_unloaded", lambda *args: False)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", download)
    return state


def close() -> str:
    return fresh_proof.require(
        None, "sw", {"id": "t1", "change": "fix", "pr_url": f"https://github.com/o/r/commit/{SHA}"}
    )


def _contents(state: dict[str, Any]) -> dict[str, str]:
    if state.get("contents"):
        raise SwarmError(state["contents"])
    return {"type": "file"}


def _read(state: dict[str, Any], path: str) -> Any:
    state["reads"].append(path)
    if path.startswith(f"{ROOT}commits/{SHA}?"):
        return {"files": state["files"]}
    if path.startswith(f"{ROOT}commits/{OLD}?"):
        return {"files": [{"filename": "scripts/product.py"}]}
    if path.startswith(f"{ROOT}commits?"):
        if state["history_pages"]:
            return state["history_pages"].get(int(path.rsplit("page=", 1)[1]), [])
        return [{"sha": SHA, "commit": {"message": "task t1"}}, *state["earlier"]]
    if "/git/trees/" in path:
        return {"tree": [], "truncated": False}
    if "/contents/" in path:
        return _contents(state)
    if path == f"{ROOT}issues/42":
        return {"created_at": "2026-12-24T00:00:00Z"}
    if "/compare/" in path:
        return {"status": state["comparison"]}
    if "/actions/workflows/" in path:
        return {"workflow_runs": [state["run"]]}
    if "/jobs?" in path:
        return {"jobs": [{"id": 8, "name": state["job_name"], "conclusion": "success"}], "total_count": 1}
    if "/artifacts?" in path:
        return {
            "artifacts": [{"id": 9, "name": "proof-reports-leg-1-attempt-2", "expired": state["expired"]}],
            "total_count": 1,
        }
    raise AssertionError(path)


@pytest.fixture
def bundle(proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    proof["log"] = (
        "2027-01-02T16:35:01Z ##[group]Run set -euo pipefail\n"
        '2027-01-02T16:35:01Z read -ra files <<< "$FILES"\n'
        '2027-01-02T16:35:01Z python -m pytest -q "${files[@]}"\n'
        "2027-01-02T16:35:01Z   FILES: tests/swarm/test_example.py\n"
        "2027-01-02T16:35:01Z ##[endgroup]\n"
        "2027-01-02T16:38:13Z tests/swarm/test_example.py::test_pass PASSED [100%]\n"
        "2027-01-02T16:38:13Z 346 passed, 2 skipped in 191.95s\n"
    )
    proof["job_name"] = "tests (1)"
    proof["workflow_error"] = "HTTP 404: Not Found"
    proof["runs"] = [proof["run"]]
    proof["job_conclusion"] = "success"

    def read(path: str) -> Any:
        path = path.replace("repos/o/agentihooks/", ROOT)
        if "/actions/workflows/proofs.yml/runs?" in path:
            raise SwarmError(proof["workflow_error"])
        if "/actions/workflows/dev-push.yml/runs?" in path:
            proof["reads"].append(path)
            return {"workflow_runs": proof["runs"]}
        if "/jobs?" in path:
            return {
                "jobs": [{"id": 8, "name": proof["job_name"], "conclusion": proof["job_conclusion"]}],
                "total_count": 1,
            }
        if "/artifacts?" in path:
            return {"artifacts": [], "total_count": 0}
        return _read(proof, path)

    monkeypatch.setattr(fresh_proof, "_read", read)
    return proof


@pytest.fixture
def durations(bundle: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    bundle["files"].append({"filename": "tests/TEST_SECONDS.json"})
    bundle["select_conclusion"] = "success"
    bundle["select_name"] = "select"
    bundle["select_log"] = (
        "2027-01-02T16:35:01Z ##[group]Run set -euo pipefail\n"
        "2027-01-02T16:35:01Z python -c 'import sys; from scripts import ci_select; "
        "ci_select.LEG_SECONDS = 200; sys.exit(ci_select.main(sys.argv[1:]))' \\\n"
        '2027-01-02T16:35:01Z   --event pull_request --legs 4 --durations "$GITHUB_WORKSPACE/tests/TEST_SECONDS.json" \\\n'
        '2027-01-02T16:35:01Z   --base "$BASE" --head HEAD --root "$GITHUB_WORKSPACE"\n'
        "2027-01-02T16:35:01Z ##[endgroup]\n"
        "2027-01-02T16:35:02Z scope=selected\n"
        "2027-01-02T16:35:02Z legs=[1]\n"
        "2027-01-02T16:35:02Z count=1\n"
        "2027-01-02T16:35:02Z files_1=tests/swarm/test_example.py\n"
    )
    original = fresh_proof._read

    def read(path: str) -> Any:
        if "/jobs?" in path:
            return {
                "jobs": [
                    {"id": 8, "name": bundle["job_name"], "conclusion": bundle["job_conclusion"]},
                    {"id": 9, "name": bundle["select_name"], "conclusion": bundle["select_conclusion"]},
                ],
                "total_count": 2,
            }
        return original(path)

    monkeypatch.setattr(fresh_proof, "_read", read)
    monkeypatch.setattr(
        github_reads, "job_log", lambda endpoint, fetch: bundle["select_log"] if "/jobs/9/logs" in endpoint else fetch()
    )
    return bundle


@pytest.mark.feature("bundle-tests-close-on-push")
def test_bundle_duration_metadata_closes_on_its_successful_selection(durations: dict[str, Any]) -> None:
    assert close() == ""


@pytest.mark.feature("bundle-tests-close-on-push")
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped", None])
def test_bundle_duration_metadata_needs_a_successful_select_job(
    durations: dict[str, Any], conclusion: str | None
) -> None:
    durations["select_conclusion"] = conclusion
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("python -c", "echo python -c"),
        ("--event pull_request", "--event push"),
        ("--durations", "--unused"),
        ("tests/TEST_SECONDS.json", "tests/OTHER_SECONDS.json"),
        ('--root "$GITHUB_WORKSPACE"', '--root "/other"'),
        ("scope=selected", "scope=none"),
        ("files_1=tests/swarm/test_example.py", "files_1="),
        ("##[endgroup]", "##[endgroup]\n##[group]Run echo selection\n##[endgroup]"),
    ],
)
def test_bundle_duration_metadata_needs_its_actual_consumer(durations: dict[str, Any], before: str, after: str) -> None:
    durations["select_log"] = durations["select_log"].replace(before, after)
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
@pytest.mark.parametrize("support", ["tests/conftest.py", "tests/fixture.json", "tests/OTHER_SECONDS.json"])
def test_bundle_selection_does_not_prove_other_support_files(durations: dict[str, Any], support: str) -> None:
    durations["files"].append({"filename": support})
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
def test_bundle_selection_cannot_replace_changed_test_execution(durations: dict[str, Any]) -> None:
    durations["log"] = durations["log"].replace("test_pass PASSED", "test_pass SKIPPED")
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
def test_bundle_without_proofs_closes_on_executed_green_push(bundle: dict[str, Any]) -> None:
    assert close() == ""


@pytest.mark.feature("bundle-tests-close-on-push")
def test_bundle_descendant_push_can_prove_the_landing(bundle: dict[str, Any]) -> None:
    bundle["run"]["head_sha"] = LATER
    assert close() == ""


@pytest.mark.feature("bundle-tests-close-on-push")
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("conclusion", "failure"),
        ("conclusion", "cancelled"),
        ("status", "in_progress"),
        ("head_branch", "main"),
        ("event", "workflow_dispatch"),
    ],
)
def test_bundle_wrong_or_incomplete_push_refuses(bundle: dict[str, Any], field: str, value: str) -> None:
    bundle["run"][field] = value
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
def test_bundle_missing_push_refuses(bundle: dict[str, Any]) -> None:
    bundle["runs"] = []
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
def test_bundle_unrelated_push_refuses(bundle: dict[str, Any]) -> None:
    bundle["run"]["head_sha"] = LATER
    bundle["comparison"] = "diverged"
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("FILES: tests/swarm/test_example.py", "FILES: tests/swarm/test_other.py"),
        ('python -m pytest -q "${files[@]}"', 'echo python -m pytest -q "${files[@]}"'),
        ('read -ra files <<< "$FILES"', "echo selection"),
        ("346 passed, 2 skipped", "2 skipped"),
        ("346 passed, 2 skipped", "1 failed, 346 passed"),
    ],
)
def test_bundle_selection_without_execution_refuses(bundle: dict[str, Any], before: str, after: str) -> None:
    bundle["log"] = bundle["log"].replace(before, after)
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
def test_bundle_failed_test_job_refuses(bundle: dict[str, Any]) -> None:
    bundle["job_conclusion"] = "failure"
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
def test_workflow_access_error_does_not_enable_push_fallback(bundle: dict[str, Any]) -> None:
    bundle["workflow_error"] = "HTTP 403: Forbidden"
    assert "needs a green dev run" in close()


@pytest.mark.feature("bundle-tests-close-on-push")
def test_agentihooks_keeps_its_report_requirement_when_workflow_read_is_missing(
    bundle: dict[str, Any],
) -> None:
    result = fresh_proof.require(
        None, "sw", {"id": "t1", "change": "fix", "pr_url": f"https://github.com/o/agentihooks/commit/{SHA}"}
    )
    assert "needs a green dev run" in result


@pytest.mark.feature("bundle-tests-close-on-push")
def test_bundle_runtime_file_keeps_its_session_check(bundle: dict[str, Any]) -> None:
    bundle["files"].append({"filename": "profiles/engineer/CLAUDE.md"})
    assert "registered fresh session check" in close()


@pytest.mark.parametrize("evidence", ["passed", "failed-run", "skipped", "missing"])
@pytest.mark.feature("job-log-without-stored-login")
def test_tests_only_close_without_a_stored_user_still_requires_executed_green_tests(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, evidence: str
) -> None:
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path / "gh"))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))

    def identity(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.CalledProcessError(1, command, stderr="could not find key user")

    monkeypatch.setattr(github_reads.subprocess, "run", identity)
    monkeypatch.setattr(github_reads, "job_log", proof["job_log"])
    if evidence == "failed-run":
        proof["run"]["conclusion"] = "failure"
    elif evidence == "skipped":
        proof["log"] = "[gw0] [100%] SKIPPED tests/swarm/test_example.py::test_one\n"
    elif evidence == "missing":
        proof["log"] = "[gw0] [100%] PASSED tests/swarm/test_other.py::test_other\n"
    assert bool(close()) == (evidence != "passed")
    if evidence == "passed":
        assert "repos/o/r/actions/jobs/8/logs" in proof["downloads"]


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_tests_only_landing_closes_on_its_executed_green_dev_tests(proof: dict[str, Any]) -> None:
    proof["files"] += [
        {"filename": path} for path in ("changelog.d/fix.fixed.md", "feature-map.d/entry.json", "feature-map.json")
    ]
    assert close() == ""
    assert any("/actions/workflows/dev-push.yml/runs?" in path for path in proof["reads"])
    assert f"{ROOT}actions/artifacts/9/zip" in proof["downloads"]
    assert f"{ROOT}actions/jobs/8/logs" in proof["downloads"]


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_later_dev_descendant_can_prove_the_landing(proof: dict[str, Any]) -> None:
    proof["run"]["head_sha"] = LATER
    assert close() == ""
    assert f"{ROOT}compare/{SHA}...{LATER}" in proof["reads"]


@pytest.mark.parametrize(
    "path",
    ["scripts/product.py", "profiles/engineer/CLAUDE.md", "hooks/context/guard.py", ".github/scripts/promote.cjs"],
)
@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_one_product_file_keeps_the_registered_check_requirement(proof: dict[str, Any], path: str) -> None:
    proof["files"].append({"filename": path})
    assert "registered fresh session check" in close()
    assert not proof["downloads"]


@pytest.mark.parametrize(
    "paths",
    [
        ["docs/pillars/swarm.md"],
        ["docs/reference/ci-lab.md", "docs/reference/index.md"],
        ["README.md", "docs/reference/index.rst"],
        ["docs/pillars/swarm.md", "changelog.d/page.fixed.md", "feature-map.d/page.json"],
    ],
)
@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_page_only_fixes_close_on_their_commit_without_test_runs(proof: dict[str, Any], paths: list[str]) -> None:
    proof["files"] = [{"filename": path} for path in paths]
    proof["run"]["conclusion"] = "failure"
    assert close() == ""
    assert not proof["downloads"]
    assert not any("/actions/" in path for path in proof["reads"])


@pytest.mark.parametrize("executed", [True, False])
@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_pages_with_tests_keep_executed_green_proof(proof: dict[str, Any], executed: bool) -> None:
    proof["files"].append({"filename": "docs/pillars/swarm.md"})
    if not executed:
        proof["log"] = ""
    refusal = close()
    assert (refusal == "") is executed
    if not executed:
        assert "green dev run" in refusal


@pytest.mark.parametrize(
    "path",
    [
        "scripts/product.py",
        "docs/example.py",
        "docs/example.sh",
        "docs/example.js",
        "AGENTS.md",
        "CLAUDE.md",
        "docs/AGENTS.md",
        "docs/CLAUDE.md",
        "tests/AGENTS.md",
        "changelog.d/CLAUDE.md",
        "profiles/engineer/README.md",
        "profiles/engineer/rules/response.md",
        ".claude/rules/response.md",
        "rules/response.md",
        "skills/example/SKILL.md",
        "docs/rules/response.md",
        "docs/skills/example/SKILL.md",
    ],
)
@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_pages_mixed_with_runtime_or_instruction_text_keep_the_check(proof: dict[str, Any], path: str) -> None:
    proof["files"] = [{"filename": "docs/pillars/swarm.md"}, {"filename": path}]
    assert "registered fresh session check" in close()
    assert not proof["downloads"]


@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_page_landing_keeps_earlier_own_runtime_changes_held(proof: dict[str, Any]) -> None:
    proof["files"] = [{"filename": "docs/pillars/swarm.md"}]
    proof["earlier"] = [{"sha": OLD, "commit": {"message": "fix task t1"}}]
    assert "registered fresh session check" in close()


@pytest.mark.parametrize("previous", ["scripts/product.py", "docs/AGENTS.md", "profiles/engineer/README.md"])
@pytest.mark.feature("pages-only-fix-closes-on-dev")
def test_page_rename_keeps_runtime_and_instruction_sources_held(proof: dict[str, Any], previous: str) -> None:
    proof["files"] = [{"filename": "docs/pillars/swarm.md", "previous_filename": previous}]
    assert "registered fresh session check" in close()


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_earlier_task_product_commit_keeps_the_check(proof: dict[str, Any]) -> None:
    proof["earlier"] = [{"sha": OLD, "commit": {"message": "first fix task t1"}}]
    assert "registered fresh session check" in close()
    assert not proof["downloads"]


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("message", ["fixes #42", "first fix task other-task refs #42"])
def test_shared_issue_commits_do_not_require_a_session_receipt(proof: dict[str, Any], message: str) -> None:
    proof["earlier"] = [{"sha": OLD, "commit": {"message": message}}]
    result = fresh_proof.require(
        None,
        "sw",
        {
            "id": "t1",
            "change": "fix",
            "issue_url": "https://github.com/o/r/issues/42",
            "pr_url": f"https://github.com/o/r/commit/{SHA}",
        },
    )
    assert result == ""
    assert proof["downloads"]


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_renamed_product_file_keeps_the_check(proof: dict[str, Any]) -> None:
    proof["files"][0]["previous_filename"] = "scripts/product.py"
    assert "registered fresh session check" in close()


GONE = "tests/swarm/test_measure_once.py"


def _took_out(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, first: str = "added", tree: dict[str, Any] | None = None
) -> None:
    """The landed commit removed a test an earlier own commit touched first; ``tree`` is what GitHub lists, no answer
    when None."""
    proof["files"].append({"filename": GONE, "status": "removed"})
    proof["earlier"] = [{"sha": OLD, "commit": {"message": "measure, task t1"}}]

    def read(path: str) -> Any:
        if path.startswith(f"{ROOT}commits/{OLD}?"):
            return {"files": [{"filename": GONE, "status": first}]}
        if "/git/trees/" in path and tree is None:
            raise SwarmError("GitHub API: timed out")
        return tree if "/git/trees/" in path else _read(proof, path)

    monkeypatch.setattr(fresh_proof, "_read", read)


def _listed(*paths: str, truncated: bool = False) -> dict[str, Any]:
    return {"tree": [{"path": path, "type": "blob"} for path in paths], "truncated": truncated}


@pytest.mark.feature("close-skips-gone-tests")
def test_a_test_the_task_added_and_took_out_again_is_not_asked_for(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _took_out(proof, monkeypatch, tree=_listed("tests/swarm/test_example.py"))
    assert close() == ""
    proof["log"] = ""
    refusal = close()
    assert "executed tests/swarm/test_example.py before" in refusal
    assert GONE not in refusal


@pytest.mark.parametrize(
    ("first", "tree"),
    [
        pytest.param("modified", _listed(), id="it stood on dev before"),
        pytest.param("removed", _listed(), id="it was deleted before"),
        pytest.param("added", _listed(GONE), id="it stands at the landed commit"),
    ],
)
@pytest.mark.feature("close-skips-gone-tests")
def test_an_older_deleted_test_and_one_that_stands_are_asked_for(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, first: str, tree: dict[str, Any]
) -> None:
    _took_out(proof, monkeypatch, first, tree)
    assert GONE in close()


@pytest.mark.parametrize("tree", [None, _listed(truncated=True)], ids=["failed", "cut"])
@pytest.mark.feature("close-skips-gone-tests")
def test_an_unreadable_tree_refuses_the_close(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tree: dict[str, Any] | None
) -> None:
    _took_out(proof, monkeypatch, tree=tree)
    assert close()


@pytest.mark.parametrize(
    "record",
    [
        {"paths": ["tests/swarm/test_other.py"]},
        {"paths": ["tests/swarm/test_example.py::test_one"]},
        {"counts": {"skipped": 3}},
        {"counts": {"passed": 2, "failed": 1}},
        {"items": 0},
        {"attempt": 1},
    ],
)
@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_green_run_without_execution_of_changed_tests_stays_refused(
    proof: dict[str, Any], record: dict[str, Any]
) -> None:
    proof["record"].update(record)
    assert close()


@pytest.mark.parametrize(
    "run",
    [
        {"head_branch": "feature"},
        {"event": "pull_request"},
        {"conclusion": "failure"},
        {"status": "in_progress"},
        {"run_attempt": 3},
    ],
)
@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_wrong_or_incomplete_run_stays_refused(proof: dict[str, Any], run: dict[str, Any]) -> None:
    proof["run"].update(run)
    assert close()


@pytest.mark.parametrize("status", ["behind", "diverged"])
@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_a_stale_or_unrelated_commit_cannot_prove_the_landing(proof: dict[str, Any], status: str) -> None:
    proof["run"]["head_sha"] = LATER
    proof["comparison"] = status
    assert close()


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_an_expired_record_cannot_prove_execution(proof: dict[str, Any]) -> None:
    proof["expired"] = True
    assert close()


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_a_green_leg_must_cover_every_changed_test_file(proof: dict[str, Any]) -> None:
    proof["files"].append({"filename": "tests/swarm/test_second.py"})
    assert close()


@pytest.mark.parametrize("log", ["", "[gw0] SKIPPED tests/swarm/test_example.py::test_one\n"])
@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_a_selected_but_unexecuted_test_file_stays_refused(proof: dict[str, Any], log: str) -> None:
    proof["log"] = log
    assert close()


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_unrelated_skips_do_not_hold_executed_changed_tests(proof: dict[str, Any]) -> None:
    proof["record"]["counts"] = {"passed": 3, "skipped": 1}
    proof["log"] += "[gw0] SKIPPED tests/swarm/test_other.py::test_unrelated\n"
    assert close() == ""


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("product", [False, True])
def test_complete_history_keeps_earlier_product_changes_held(proof: dict[str, Any], product: bool) -> None:
    unrelated = [{"sha": f"{number:040x}", "commit": {"message": "another task"}} for number in range(100)]
    proof["history_pages"] = {page: unrelated for page in range(1, 11)}
    if product:
        proof["history_pages"][11] = [{"sha": OLD, "commit": {"message": "task t1"}}]
    result = close()
    assert ("registered fresh session check" in result) if product else result == ""
    assert any(path.endswith("page=11") for path in proof["reads"])


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("support", ["tests/conftest.py", "tests/fixtures/data.json"])
@pytest.mark.parametrize("dependency", ["units", "files", "outside"])
def test_fixture_only_landing_requires_its_recorded_consumers(
    proof: dict[str, Any], support: str, dependency: str
) -> None:
    proof["files"] = [{"filename": support}]
    entry = {"units": [0] if dependency == "units" else [], dependency: [0] if dependency == "units" else [support]}
    proof["manifest"] = (
        "manifest",
        {"units": [f"{support}::fixture"], "tests": {"tests/swarm/test_example.py::test_one": entry}},
    )
    assert close() == ""


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("evidence", ["missing", "unmapped", "omitted", "skipped"])
def test_fixture_without_executed_consumers_stays_refused(proof: dict[str, Any], evidence: str) -> None:
    support = "tests/conftest.py"
    proof["files"] = [{"filename": support}]
    if evidence != "missing":
        consumers = {} if evidence == "unmapped" else {"tests/swarm/test_example.py::test_one": {"units": [0]}}
        proof["manifest"] = ("manifest", {"units": [support], "tests": consumers})
    if evidence == "omitted":
        proof["record"]["paths"] = ["tests/other.py"]
    if evidence == "skipped":
        proof["log"] = "SKIPPED tests/swarm/test_example.py::test_one\n"
    assert close() != ""


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("hosted", [False, True])
def test_registered_passed_receipt_keeps_its_existing_closure(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, hosted: bool
) -> None:
    monkeypatch.setattr(fresh_proof, "passed", lambda *args: True)
    check = "hosted-check" if hosted else next(iter(fresh_proof.CHECKS))
    monkeypatch.setattr(fresh_proof, "served", lambda *args: frozenset({check}))
    task = {
        "id": "t1",
        "change": "fix",
        "pr_url": f"https://github.com/o/r/commit/{SHA}",
        fresh_proof.FIELD: check,
    }
    assert fresh_proof.require(None, "sw", task) == ""
    assert proof["reads"] == []


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("job_name", ["tests leg 1", "tests-one / execute"])
def test_focused_proofs_on_dev_can_prove_the_changed_tests(proof: dict[str, Any], job_name: str) -> None:
    proof["run"]["event"] = "workflow_dispatch"
    proof["run"]["head_sha"] = LATER
    proof["job_name"] = job_name
    assert close() == ""
    assert any("/actions/workflows/proofs.yml/runs?" in path for path in proof["reads"])


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("outcome", ["", "SKIPPED tests/swarm/test_example.py::test_one\n"])
def test_focused_proofs_on_dev_must_execute_the_changed_tests(proof: dict[str, Any], outcome: str) -> None:
    proof["run"]["event"] = "workflow_dispatch"
    proof["job_name"] = "tests-one / execute"
    proof["log"] = outcome
    assert close() != ""


@pytest.mark.feature("close-proof-gathered-first")
@pytest.mark.parametrize("own", [True, False])
def test_a_run_of_the_landed_commit_is_read_before_the_newest_runs(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    read, newest = fresh_proof._read, {**proof["run"], "id": 6, "head_sha": LATER}

    def listed(path: str) -> Any:
        found = read(path)
        if "/actions/workflows/" not in path:
            return found
        if f"head_sha={SHA}" in path:
            return found if own else {"workflow_runs": []}
        return {"workflow_runs": [newest]}

    monkeypatch.setattr(fresh_proof, "_read", listed)
    assert close() == ""
    assert any("/actions/runs/6/" in path for path in proof["reads"]) is not own
    assert len([path for path in proof["downloads"] if path.endswith("/zip")]) == 1


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("older", [SHA, LATER], ids=["of-the-landed-commit", "of-later-pushes"])
@pytest.mark.parametrize("newest", ["executed", "executed-after-a-stalled-report", "not-executed", "red"])
def test_the_newest_green_run_is_read_beside_four_older_ones(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, older: str, newest: str
) -> None:
    read, fetch, passed = fresh_proof._read, github_reads.rest, proof["log"]
    download = merge_queue.GitHubSourceControl.download
    pushes = [
        {**proof["run"], "id": number, "head_sha": older, "created_at": f"2026-12-27T0{number - 10}:00:00Z"}
        for number in (14, 13, 12, 11)
    ]
    last = {
        **proof["run"],
        "id": 15,
        "head_sha": LATER,
        "event": "workflow_dispatch",
        "conclusion": "failure" if newest == "red" else "success",
        "created_at": "2026-12-27T09:00:00Z",
    }

    def listed(path: str) -> Any:
        if "/actions/workflows/" in path:
            runs = pushes if "/dev-push.yml/" in path else [last]
            return {
                "workflow_runs": [
                    run for run in runs if f"head_sha={run['head_sha']}" in path or "head_sha=" not in path
                ]
            }
        answer = read(path)
        if "/actions/runs/15/" in path and "/artifacts?" in path:
            return {"artifacts": [{**answer["artifacts"][0], "id": 15}]}
        if "/actions/runs/15/" in path and "/jobs?" in path:
            return {"jobs": [{**answer["jobs"][0], "id": 15}]}
        return answer

    def logged(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        proof["log"] = passed if "/jobs/15/" in args[1] and newest != "not-executed" else ""
        return fetch(caller, args, **options)

    def fetching(self: Any, path: str, *, deadline: Any) -> bytes:
        if newest == "executed-after-a-stalled-report" and path.endswith("/artifacts/9/zip"):
            raise subprocess.TimeoutExpired("report", 30)
        return download(self, path, deadline=deadline)

    monkeypatch.setattr(fresh_proof, "_read", listed)
    monkeypatch.setattr(github_reads, "rest", logged)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", fetching)
    assert (close() == "") is newest.startswith("executed")
    assert len([path for path in proof["downloads"] if path.endswith("/zip")]) <= 5


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("outcome", ["executed", "large-report", "wrong-test", "red", "without-fix"])
def test_own_proof_is_found_behind_three_newer_green_runs(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    read, fetch, passed = fresh_proof._read, github_reads.rest, proof["log"]
    listings: list[str] = []
    landed = [{**proof["run"], "id": number} for number in range(24, 20, -1)]
    newer = [
        {**proof["run"], "id": number, "head_sha": LATER, "created_at": f"2026-12-28T0{number - 10}:00:00Z"}
        for number in (14, 13, 12)
    ]
    own = {
        **proof["run"],
        "head_sha": OLD if outcome == "without-fix" else LATER,
        "event": "workflow_dispatch",
        "conclusion": "failure" if outcome == "red" else "success",
    }
    if outcome == "wrong-test":
        proof["record"]["paths"] = ["tests/swarm/test_other.py"]

    def listed(path: str) -> Any:
        if "/actions/workflows/" in path:
            listings.append(path)
            runs = [*newer, *landed] if "/dev-push.yml/" in path else [own]
            return {
                "workflow_runs": [
                    run for run in runs if f"head_sha={run['head_sha']}" in path or "head_sha=" not in path
                ]
            }
        if "/compare/" in path and path.endswith(f"...{OLD}"):
            return {"status": "diverged"}
        if outcome == "large-report" and "/runs/7/" not in path and "/artifacts?" in path:
            raise subprocess.TimeoutExpired("forty-three reports", 90)
        answer = read(path)
        if "/artifacts?" in path:
            number = int(path.split("/runs/")[1].split("/")[0])
            return {"artifacts": [{**answer["artifacts"][0], "id": number}]}
        if "/jobs?" in path:
            number = int(path.split("/runs/")[1].split("/")[0])
            return {"jobs": [{**answer["jobs"][0], "id": number}]}
        return answer

    def logged(caller: str, args: list[str], **options: Any) -> subprocess.CompletedProcess[Any]:
        proof["log"] = passed if "/jobs/7/" in args[1] else ""
        return fetch(caller, args, **options)

    monkeypatch.setattr(fresh_proof, "_read", listed)
    monkeypatch.setattr(github_reads, "rest", logged)
    answer = close()
    assert (answer == "") is (outcome in ("executed", "large-report"))
    assert len(listings) <= 5
    assert len([path for path in proof["downloads"] if path.endswith("/zip")]) <= 28
    if outcome in ("executed", "large-report"):
        assert listings[0].startswith(f"{ROOT}actions/workflows/proofs.yml/runs?")
        assert any("/artifacts/7/zip" in path for path in proof["downloads"])


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_own_proof_search_keeps_a_fixed_request_budget(proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    read = fresh_proof._read
    listings: list[str] = []
    proof["log"] = ""
    proof["record"]["paths"] = ["tests/swarm/test_other.py"]
    focused = [{**proof["run"], "id": number, "event": "workflow_dispatch"} for number in range(100, 120)]
    pushes = [{**proof["run"], "id": number} for number in range(200, 220)]

    def listed(path: str) -> Any:
        if "/actions/workflows/" in path:
            listings.append(path)
            return {"workflow_runs": focused if "/proofs.yml/" in path else pushes}
        return read(path)

    monkeypatch.setattr(fresh_proof, "_read", listed)
    assert "test_example.py" in close()
    assert len(listings) <= 5
    assert len([path for path in proof["downloads"] if path.endswith("/zip")]) <= 28


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("large", [False, True])
def test_unrelated_focused_reports_do_not_hide_the_small_own_proof(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, large: bool
) -> None:
    read = fresh_proof._read
    download = merge_queue.GitHubSourceControl.download
    listings: list[str] = []
    jobs: list[str] = []
    proof["run"].update(head_sha=LATER, event="workflow_dispatch")
    newer = [{**proof["run"], "id": number} for number in range(14, 10, -1)]

    def listed(path: str) -> Any:
        if "/actions/workflows/" in path:
            listings.append(path)
            runs = [*newer, proof["run"]] if "/proofs.yml/" in path and "head_sha=" not in path else []
            return {"workflow_runs": runs}
        answer = read(path)
        if "/artifacts?" in path:
            number = int(path.split("/runs/")[1].split("/")[0])
            return {
                "artifacts": [
                    {
                        **answer["artifacts"][0],
                        "id": number * 100 + leg,
                        "name": f"proof-reports-leg-{leg}-attempt-2",
                    }
                    for leg in range(1, 44 if large and number != 7 else 2)
                ]
            }
        if "/jobs?" in path:
            jobs.append(path)
        return answer

    def fetching(self: Any, path: str, *, deadline: Any) -> bytes:
        if not path.endswith("/zip"):
            return download(self, path, deadline=deadline)
        proof["downloads"].append(path)
        number = int(path.split("/artifacts/")[1].split("/")[0])
        if large and number != 701:
            raise subprocess.TimeoutExpired("forty-three reports", 90)
        record = {**proof["record"], "leg": number % 100}
        if number != 701:
            record["paths"] = ["tests/swarm/test_other.py"]
        content = io.BytesIO()
        with zipfile.ZipFile(content, "w") as archive:
            archive.writestr(f"focused-leg-{record['leg']}.json", json.dumps(record))
        return content.getvalue()

    monkeypatch.setattr(fresh_proof, "_read", listed)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", fetching)
    assert close() == ""
    assert len(listings) <= 5
    assert jobs and all("/runs/7/" in path for path in jobs)
    archives = [path for path in proof["downloads"] if path.endswith("/zip")]
    assert len(archives) <= 28
    if large:
        assert all("/artifacts/701/zip" in path for path in archives)


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("readers", [229, 317])
def test_plant_closes_on_its_selected_dev_consumers(proof: dict[str, Any], readers: int) -> None:
    support = "tests/ci_lab/plants/lint.hold-the-fastmcp-source-contract.json"
    changed = "tests/swarm/test_example.py"
    consumers = [changed, "tests/test_plant_catalogue.py", "tests/test_plant_names.py"]
    proof["files"] = [{"filename": support}, {"filename": changed}]
    proof["manifest"] = (
        "manifest",
        {
            "units": [],
            "tests": {
                f"{path}::test_one": {"units": [], "files": [support]}
                for path in [*consumers, *(f"tests/test_reader_{index}.py" for index in range(readers - 3))]
            },
        },
    )
    proof["record"]["paths"] = consumers
    proof["log"] = "".join(f"PASSED {path}::test_one\n" for path in consumers)
    assert close() == ""


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("outcome", ["PASSED", "SKIPPED", "FAILED"])
def test_selected_support_consumers_must_all_pass(proof: dict[str, Any], outcome: str) -> None:
    support = "tests/fixtures/data.json"
    consumers = ["tests/swarm/test_example.py", "tests/test_fixture_reader.py"]
    proof["files"] = [{"filename": support}]
    proof["manifest"] = (
        "manifest",
        {"units": [], "tests": {f"{path}::test_one": {"units": [], "files": [support]} for path in consumers}},
    )
    proof["record"]["paths"] = consumers
    proof["log"] += f"{outcome} {consumers[1]}::test_one\n"
    assert (close() == "") is (outcome == "PASSED")


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_support_selection_cannot_hide_a_changed_test(proof: dict[str, Any]) -> None:
    support, missing = "tests/fixtures/data.json", "tests/test_missing.py"
    proof["files"] = [{"filename": support}, {"filename": missing}]
    proof["manifest"] = (
        "manifest",
        {"units": [], "tests": {"tests/swarm/test_example.py::test_one": {"units": [], "files": [support]}}},
    )
    assert missing in close()


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_every_support_file_needs_a_selected_consumer(proof: dict[str, Any]) -> None:
    support, missing = "tests/fixtures/one.json", "tests/fixtures/two.json"
    proof["files"] = [{"filename": support}, {"filename": missing}]
    proof["manifest"] = (
        "manifest",
        {
            "units": [],
            "tests": {
                "tests/swarm/test_example.py::test_one": {"units": [], "files": [support]},
                "tests/test_unselected.py::test_one": {"units": [], "files": [missing]},
            },
        },
    )
    assert missing in close()


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_missing_test_proof_bounds_the_historical_run_search(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = "tests/test_missing.py"
    proof["files"] = [{"filename": missing}]
    read = fresh_proof._read

    def listed(path: str) -> Any:
        if "/actions/workflows/" in path:
            return {"workflow_runs": [{**proof["run"], "id": index} for index in range(100, 120)]}
        return read(path)

    monkeypatch.setattr(fresh_proof, "_read", listed)
    answer = close()
    assert len([path for path in proof["downloads"] if "/artifacts/" in path]) <= 4
    assert len([path for path in proof["downloads"] if "/tarball/" in path]) == 1
    assert len(proof["downloads"]) <= 5
    assert missing in answer


@pytest.mark.feature("close-names-unread-proof")
@pytest.mark.parametrize("cause", ["not-executed", "report-time", "whole-time", "no-run"])
def test_the_refusal_names_each_run_and_why_it_did_not_count(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, cause: str
) -> None:
    from scripts.swarm import tests_only_proof

    clock = [0.0]
    download = merge_queue.GitHubSourceControl.download

    def fetching(self: Any, path: str, *, deadline: Any) -> bytes:
        if path.endswith("/zip") and cause.endswith("time"):
            clock[0] += 91 if cause == "whole-time" else 30
            raise subprocess.TimeoutExpired("report", 30)
        return download(self, path, deadline=deadline)

    monkeypatch.setattr(tests_only_proof, "Deadline", timed(clock))
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", fetching)
    if cause == "not-executed":
        proof["log"] = ""
    if cause == "no-run":
        proof["run"]["conclusion"] = "failure"
    refusal = close()
    said = {
        "not-executed": "run 7: it did not execute tests/swarm/test_example.py",
        "report-time": "run 7: its test report was not read, time was up",
        "whole-time": "run 7: its test report was not read, time was up",
        "no-run": "no green dev run holds the landed commit",
    }[cause]
    assert said in refusal
    assert ("run the same command again" in refusal) is (cause == "whole-time")
    spent = {"report-time": 30, "whole-time": 91}.get(cause, 0)
    lines = [record.getMessage() for record in caplog.records if record.name == tests_only_proof.__name__]
    assert lines == [f"{refusal} ({spent} seconds)"]


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize("stalled", [False, True])
def test_support_manifest_requests_share_the_close_deadline(
    proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch, stalled: bool
) -> None:
    from scripts.swarm import tests_only_proof

    support = "tests/fixtures/data.json"
    manifest = {
        "commit": SHA,
        "units": [],
        "tests": {"tests/swarm/test_example.py::test_one": {"units": [], "files": [support]}},
    }
    proof["files"] = [{"filename": support}]
    read = fresh_proof._read
    download = merge_queue.GitHubSourceControl.download
    limits: list[float] = []

    def recorded(path: str) -> Any:
        if "/workflows/test.yml/runs?" in path:
            return {
                "workflow_runs": [
                    {
                        **proof["run"],
                        "id": 70,
                        "path": ".github/workflows/test.yml",
                        "repository": {"full_name": "o/r"},
                        "updated_at": "2026-12-27T05:00:00Z",
                    }
                ]
            }
        if "/runs/70/artifacts?" in path:
            return {
                "artifacts": [
                    {"id": 19, "name": name, "expired": False}
                    for name in [tests_only_proof.ci_test_plan.PACKED, *tests_only_proof.ci_test_plan.COVERAGE]
                ]
            }
        if "/runs/70/attempts/" in path:
            return {"jobs": [{"name": tests_only_proof.ci_test_plan.COPY_JOB, "conclusion": "success"}]}
        return read(path)

    def fetching(self: Any, path: str, *, deadline: Any) -> bytes:
        if path.endswith("/artifacts/19/zip"):
            limits.append(deadline.live())
            if stalled:
                raise subprocess.TimeoutExpired("manifest request", deadline.live())
            return b"manifest"
        return download(self, path, deadline=deadline)

    monkeypatch.setattr(tests_only_proof, "_record", proof["lookup"])
    monkeypatch.setattr(tests_only_proof.ci_test_plan, "_manifest", lambda data: manifest)
    monkeypatch.setattr(fresh_proof, "_read", recorded)
    monkeypatch.setattr(merge_queue.GitHubSourceControl, "download", fetching)
    answer = close()
    assert len(limits) == 1
    assert 0 < limits[0] <= 30
    assert support in answer if stalled else answer == ""


@pytest.mark.feature("support-record-found")
@pytest.mark.parametrize(
    ("rounds", "closes", "opened", "downloaded"),
    [
        ([ended()], True, 1, 1),
        ([ended("failure")], True, 1, 1),
        ([*[ended("cancelled")] * 3, ended("skipped"), ended()], True, 1, 1),
        ([*[ended(record="")] * 3, ended()], True, 4, 1),
        ([*[ended(record="f" * 40)] * 2, ended()], True, 3, 3),
        ([*[ended(record="f" * 40)] * 3, ended()], False, 3, 3),
        ([*[ended(record="")] * 30, ended()], False, 20, 0),
        ([ended(at=LATE)], False, 0, 0),
        ([ended(at=LATE), ended()], True, 1, 1),
    ],
    ids=["newest", "red", "cancelled", "recordless", "third", "fourth", "bounded", "late", "behind late"],
)
def test_a_support_file_close_finds_the_newest_rounds_with_a_record(
    rounds: list[dict[str, Any]], closes: bool, opened: int, downloaded: int
) -> None:
    github = GitHub(rounds)
    answer = refusal(github)
    assert (answer == "") is closes
    assert answer is not None
    assert (github.listings, len(github.opened), len(github.downloaded)) == (1, opened, downloaded)
