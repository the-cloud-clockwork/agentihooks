import hashlib
import os
import subprocess
import time
import zipfile
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]
_RETRY = "./.github/actions/retry-download"
_RETRY_UPLOAD = "./.github/actions/retry-upload"
pytestmark = pytest.mark.unit


def _action():
    return yaml.safe_load((_ROOT / ".github/actions/retry-download/action.yml").read_text())


def _upload_action():
    return yaml.safe_load((_ROOT / ".github/actions/retry-upload/action.yml").read_text())


def _steps(job):
    return yaml.safe_load((_ROOT / ".github/workflows/test.yml").read_text())["jobs"][job]["steps"]


_APP = {"client-id": "${{ secrets.TCC_CI_CLIENT_ID }}", "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}"}
_REFETCH = "steps.primary.outcome == 'failure' || steps.verify.outcome == 'failure'"
_SPLIT_VERIFY = (
    "python3 -c 'import json, sys; from pathlib import Path;"
    " [json.loads(Path(path).read_text()) for path in sys.argv[1:]]' ~/dev-durations/.test_durations*"
)
_SHARD_VERIFY = '[[ "$(sha256sum .test_durations | cut -d \' \' -f 1)" == "$(< durations.sha256)" ]]'
_JSON_VERIFY = (
    "python3 -c 'import json, sys; from pathlib import Path;"
    " [json.loads(Path(path).read_text()) for path in sys.argv[1:]]'"
)
_COLLECTED_VERIFY = f"{_JSON_VERIFY} collected-data/collected.json"
_REUSED_VERIFY = f"{_JSON_VERIFY} reused-plan/reused-tests.json"


def _fallback():
    return next(s for s in _action()["runs"]["steps"] if s.get("name") == "Download through the REST artifacts API")


def test_one_download_then_a_rest_fallback_only_when_it_fails_or_arrives_torn():
    primary, verify, mint, fallback, refetched = _action()["runs"]["steps"]
    assert primary["uses"] == "actions/download-artifact@v8.0.2"
    assert primary["continue-on-error"] is True and "if" not in primary
    assert primary["with"] == {"name": "${{ inputs.name }}", "path": "${{ inputs.path || github.workspace }}"}
    assert verify["id"] == "verify"
    assert verify["if"] == "steps.primary.outcome == 'success' && inputs.verify != ''"
    assert verify["continue-on-error"] is True
    assert verify["env"]["VERIFY"] == "${{ inputs.verify }}"
    assert mint["uses"] == "actions/create-github-app-token@v3.2.0"
    assert mint["if"].startswith(f"({_REFETCH}) && ")
    assert mint["with"]["permission-actions"] == "read"
    assert fallback["if"] == _REFETCH
    assert fallback["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    assert "continue-on-error" not in fallback
    assert "actions/artifacts/$id/zip" in fallback["run"]
    assert "${{" not in fallback["run"]
    assert refetched["if"] == f"({_REFETCH}) && inputs.verify != ''"
    assert "continue-on-error" not in refetched
    assert refetched["env"] == verify["env"]


def _run_fallback(tmp_path, gh, token="app-token", attempt="1"):
    tools = tmp_path / "bin"
    tools.mkdir(exist_ok=True)
    (tools / "gh").write_text(f'#!/usr/bin/env bash\necho "$*" >> {tmp_path}/calls\n{gh}\n')
    (tools / "gh").chmod(0o755)
    env = {
        **os.environ,
        **_fallback()["env"],
        "PATH": f"{tools}:{os.environ['PATH']}",
        "GH_TOKEN": token,
        "ARTIFACT": "split-3.12",
        "HOME": str(tmp_path),
        "DEST": "~/out",
        "ATTEMPT_SECONDS": attempt,
        "WAIT_SECONDS": "0",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "7",
    }
    started = time.monotonic()
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", _fallback()["run"]],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done, time.monotonic() - started


@pytest.mark.wall_clock
def test_a_stalled_rest_attempt_ends_within_its_timeout(tmp_path):
    done, elapsed = _run_fallback(tmp_path, "sleep 300")
    assert done.returncode == 1
    assert done.stdout.count("::warning title=Retried download::REST attempt") == 3
    assert "exceeded 1s" in done.stdout
    assert elapsed < 15


def test_the_rest_fallback_fetches_the_artifact_by_id(tmp_path):
    archive = tmp_path / "artifact.zip"
    with zipfile.ZipFile(archive, "w") as packed:
        packed.writestr(".test_durations", "{}")
    gh = f'case "$*" in *"/artifacts?name="*) echo 42 ;; *"/artifacts/42/zip"*) cat {archive} ;; *) exit 1 ;; esac'
    done, _ = _run_fallback(tmp_path, gh, attempt="30")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (tmp_path / "out/.test_durations").read_text() == "{}"
    calls = (tmp_path / "calls").read_text().splitlines()
    assert calls[0].startswith("api repos/o/r/actions/runs/7/artifacts?name=split-3.12&per_page=100 --jq")
    assert calls[1] == "api repos/o/r/actions/artifacts/42/zip"


def test_the_rest_fallback_without_an_app_token_stays_red(tmp_path):
    done, _ = _run_fallback(tmp_path, "exit 0", token="")
    assert done.returncode == 1
    assert "no App token was minted" in done.stdout
    assert not (tmp_path / "calls").exists()


@pytest.mark.parametrize(
    "job, name, given",
    [
        (
            "split",
            "Download the queued run's dev durations",
            {"name": "dev-durations", "path": "~/dev-durations", "verify": _SPLIT_VERIFY, **_APP},
        ),
        (
            "unit",
            "Download the durations this run splits on",
            {"name": "split-${{ matrix.python-version }}", "verify": _SHARD_VERIFY, **_APP},
        ),
    ],
)
def test_the_durations_downloads_retry_in_place(job, name, given):
    step = next(s for s in _steps(job) if s.get("name") == name)
    assert step["uses"] == _RETRY
    assert step["with"] == given


def _verify(tmp_path, command, name="Verify the download"):
    step = next(s for s in _action()["runs"]["steps"] if s.get("name") == name)
    env = {**os.environ, **step["env"], "VERIFY": command, "ARTIFACT": "split-3.12", "HOME": str(tmp_path)}
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


_TORN = '{\n    "t.py::a": 2.0,\n    "t.py::b'


@pytest.mark.parametrize("version", ['{"t.py::a": 3.0}', _TORN, None])
def test_the_split_verify_refetches_only_a_torn_or_missing_dev_durations_file(tmp_path, version):
    folder = tmp_path / "dev-durations"
    folder.mkdir()
    if version is not None:
        (folder / ".test_durations").write_text('{"t.py::a": 2.0}')
        (folder / ".test_durations-3.12").write_text(version)
    torn = version != '{"t.py::a": 3.0}'
    done = _verify(tmp_path, _SPLIT_VERIFY)
    assert done.returncode == (1 if torn else 0), done.stdout + done.stderr
    assert ("downloaded torn" in done.stdout) is torn


@pytest.mark.parametrize("torn", [False, True])
def test_a_refetch_still_torn_is_red(tmp_path, torn):
    (tmp_path / "durations.sha256").write_text(hashlib.sha256(b"{}").hexdigest() + "\n")
    (tmp_path / ".test_durations").write_text(_TORN if torn else "{}")
    done = _verify(tmp_path, _SHARD_VERIFY, name="Verify the refetch")
    assert done.returncode == (1 if torn else 0), done.stdout + done.stderr
    assert ("still torn after the REST refetch" in done.stdout) is torn


@pytest.mark.parametrize("torn", [False, True])
def test_the_shard_verify_refetches_durations_whose_hash_does_not_match(tmp_path, torn):
    whole = '{"t.py::a": 2.0}\n'
    (tmp_path / "durations.sha256").write_text(hashlib.sha256(whole.encode()).hexdigest() + "\n")
    (tmp_path / ".test_durations").write_text(_TORN if torn else whole)
    done = _verify(tmp_path, _SHARD_VERIFY)
    assert done.returncode == (1 if torn else 0), done.stdout + done.stderr
    assert ("downloaded torn" in done.stdout) is torn


@pytest.mark.parametrize(
    "name, given",
    [
        (
            "Download collected tests",
            {
                "name": "collected-${{ matrix.python-version }}",
                "path": "collected-data",
                "verify": _COLLECTED_VERIFY,
                **_APP,
            },
        ),
        (
            "Download the tests this run reuses",
            {
                "name": "reused-tests-${{ matrix.python-version }}",
                "path": "reused-plan",
                "verify": _REUSED_VERIFY,
                **_APP,
            },
        ),
    ],
)
def test_the_shard_check_downloads_refetch_a_torn_file(name: str, given: dict[str, str]) -> None:
    step = next(s for s in _steps("shard-check") if s.get("name") == name)
    assert step["uses"] == _RETRY
    assert step["with"] == given


@pytest.mark.parametrize(
    "path, command",
    [("collected-data/collected.json", _COLLECTED_VERIFY), ("reused-plan/reused-tests.json", _REUSED_VERIFY)],
)
@pytest.mark.parametrize("state", ["whole", "torn", "missing"])
def test_the_shard_check_verify_refetches_a_torn_or_missing_file(
    tmp_path: Path, path: str, command: str, state: str
) -> None:
    target = tmp_path / path
    target.parent.mkdir()
    whole = '{"tests": ["t.py::a", "t.py::b"]}'
    if state != "missing":
        target.write_text(whole if state == "whole" else whole[:20])
    done = _verify(tmp_path, command)
    assert done.returncode == (0 if state == "whole" else 1), done.stdout + done.stderr
    assert ("downloaded torn" in done.stdout) is (state != "whole")


_UPLOAD_WITH = {
    "name": "${{ inputs.name }}",
    "path": "${{ inputs.path }}",
    "include-hidden-files": "${{ inputs.include-hidden-files }}",
    "if-no-files-found": "${{ inputs.if-no-files-found }}",
    "retention-days": "${{ inputs.retention-days }}",
    "overwrite": True,
}


_LIVE = "inputs.after-cancel == 'true' || !cancelled()"


def test_the_upload_is_tried_three_times_overwriting_and_only_the_last_failure_is_red():
    steps = _upload_action()["runs"]["steps"]
    uploads = [s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 3
    assert [s.get("continue-on-error", False) for s in uploads] == [True, True, False]
    assert uploads[0]["if"] == f"steps.files.outputs.found == 'true' && ({_LIVE})"
    for before, after in zip(uploads, uploads[1:]):
        assert after["if"] == f"steps.{before['id']}.outcome == 'failure' && ({_LIVE})"
    for upload in uploads:
        assert upload["with"] == _UPLOAD_WITH


def test_every_upload_attempt_runs_the_results_api_backend_that_lists_a_digest() -> None:
    steps = _upload_action()["runs"]["steps"]
    uploads = [s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 3
    assert all(upload["uses"] == "actions/upload-artifact@v4" for upload in uploads)


def test_a_path_matching_nothing_is_decided_once_before_any_attempt():
    steps = _upload_action()["runs"]["steps"]
    files = steps[0]
    assert files["id"] == "files"
    assert files["if"] == _LIVE
    assert "continue-on-error" not in files
    assert files["run"] == 'bash "$GITHUB_ACTION_PATH/find.sh"'
    assert files["env"] == {
        "ARTIFACT": "${{ inputs.name }}",
        "PATHS": "${{ inputs.path }}",
        "INCLUDE_HIDDEN": "${{ inputs.include-hidden-files }}",
        "IF_NO_FILES_FOUND": "${{ inputs.if-no-files-found }}",
    }


def test_every_attempt_is_armed_before_and_released_after_its_upload():
    steps = _upload_action()["runs"]["steps"]
    uploads = [i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/upload-artifact@")]
    for attempt, i in enumerate(uploads, 1):
        arm, release = steps[i - 1], steps[i + 1]
        assert arm["if"] == steps[i]["if"]
        assert arm["run"].splitlines()[-1] == 'bash "$GITHUB_ACTION_PATH/watchdog.sh" arm'
        assert release["run"] == 'bash "$GITHUB_ACTION_PATH/watchdog.sh" disarm'
        assert release["if"].startswith("always() && ")
        for step in (arm, release):
            assert step["env"] == {
                "ARTIFACT": "${{ inputs.name }}",
                "ATTEMPT": str(attempt),
                "ATTEMPT_SECONDS": "${{ inputs.attempt-seconds }}",
                "UPLOAD_PROCESS": "upload-artifact/[^ ]*/dist/upload/index\\.js",
            }
    assert steps[uploads[0] + 1]["if"] == "always() && steps.files.outputs.found == 'true'"
    assert steps[uploads[1] + 1]["if"] == "always() && steps.first.outcome == 'failure'"
    assert steps[uploads[2] + 1]["if"] == "always() && steps.second.outcome == 'failure'"


def test_every_absorbed_upload_failure_settles_waits_and_warns_before_the_next_attempt():
    steps = _upload_action()["runs"]["steps"]
    uploads = [i for i, s in enumerate(steps) if s.get("uses", "").startswith("actions/upload-artifact@")]
    for attempt, (before, after, wait) in enumerate(zip(uploads, uploads[1:], ("sleep 10", "sleep 20")), 1):
        between = steps[before + 2 : after]
        assert len(between) == 2
        settle, waits = between
        assert settle["name"] == f"Settle attempt {attempt}"
        assert settle["if"] == waits["if"] == steps[after]["if"]
        assert settle["continue-on-error"] is True
        assert settle["uses"] == "actions/github-script@v7"
        assert settle["env"] == {
            "ARTIFACT": "${{ inputs.name }}",
            "SETTLE_SECONDS": "${{ inputs.settle-seconds }}",
            "SETTLE_SCRIPT": "${{ github.action_path }}/settle.py",
        }
        assert "process.env.SETTLE_SCRIPT" in settle["with"]["script"]
        assert settle["with"]["github-token"] == "none"
        assert "::warning title=Retried upload::" in waits["run"]
        assert wait in waits["run"]
        assert "${{" not in waits["run"]


def test_a_missing_file_stays_red_by_default_only_where_the_caller_asks():
    inputs = _upload_action()["inputs"]
    assert inputs["if-no-files-found"]["default"] == "warn"
    assert inputs["include-hidden-files"]["default"] == "false"
    assert inputs["attempt-seconds"]["default"] == "120"
    assert inputs["after-cancel"]["default"] == "false"
    assert all(inputs[name]["required"] for name in ("name", "path", "retention-days"))


_UPLOAD_SCRIPTS = _ROOT / ".github/actions/retry-upload"


def _find(tmp_path, paths, mode="error", hidden="false"):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    output = tmp_path / "output"
    output.write_text("")
    env = {
        **os.environ,
        "HOME": str(tmp_path),
        "GITHUB_OUTPUT": str(output),
        "ARTIFACT": "coverage-3.12-5",
        "PATHS": paths,
        "INCLUDE_HIDDEN": hidden,
        "IF_NO_FILES_FOUND": mode,
    }
    done = subprocess.run(
        ["bash", str(_UPLOAD_SCRIPTS / "find.sh")], cwd=work, env=env, capture_output=True, text=True, timeout=30
    )
    return done, output.read_text()


@pytest.mark.parametrize(
    "mode, code, said",
    [
        ("error", 1, "::error title=Retried upload::No files match the path of coverage-3.12-5"),
        ("warn", 0, "::warning title=Retried upload::No files match the path of coverage-3.12-5"),
        ("ignore", 0, "No files match the path of coverage-3.12-5; nothing uploaded."),
    ],
    ids=["error", "warn", "ignore"],
)
def test_a_path_matching_nothing_ends_before_any_attempt(tmp_path, mode, code, said):
    done, output = _find(tmp_path, ".coverage\njs-coverage/\n", mode)
    assert done.returncode == code, done.stderr
    assert output == "found=false\n"
    assert said in done.stdout
    assert ("::" in done.stdout) == (mode != "ignore")


@pytest.mark.parametrize(
    "layout, paths, hidden, found",
    [
        ({"work/.coverage.1": "x"}, ".coverage\n.coverage.*\n", "true", True),
        ({"work/.coverage.1": "x"}, ".coverage\n.coverage.*\n", "false", False),
        ({"work/js-coverage/a.json": "x"}, "js-coverage/\n", "false", True),
        ({"work/js-coverage/.a.json": "x"}, "js-coverage/\n", "false", False),
        ({"work/js-coverage/.a.json": "x"}, "js-coverage/\n", "true", True),
        ({"work/empty/": None}, "empty/\n", "true", False),
        ({"coverage-baseline/baseline.json": "x"}, "~/coverage-baseline\n", "false", True),
        ({"work/reports/deep/report.txt": "x"}, "reports/**/*.txt\n", "false", True),
        ({"work/cov/skip.txt": "x"}, "cov/*\n!cov/skip.txt\n", "false", False),
        ({"work/cov/skip.txt": "x", "work/cov/kept.txt": "x"}, "cov/*\n!cov/skip.txt\n", "false", True),
        ({}, "nope/*\n!nope/skip.txt\n", "false", False),
        ({"work/empty/": None}, "empty/*\n", "true", False),
    ],
    ids=[
        "hidden",
        "hidden-excluded",
        "folder",
        "folder-hidden",
        "folder-hidden-kept",
        "empty",
        "home",
        "deep",
        "exclusion",
        "exclusion-partial",
        "exclusion-nothing",
        "dot-entries",
    ],
)
def test_the_path_is_resolved_as_the_upload_resolves_it(tmp_path, layout, paths, hidden, found):
    for name, text in layout.items():
        target = tmp_path / name
        if text is None:
            target.mkdir(parents=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
    done, output = _find(tmp_path, paths, "error", hidden)
    assert output == f"found={str(found).lower()}\n"
    assert done.returncode == (0 if found else 1), done.stdout + done.stderr


def _watchdog(tmp_path, action, seconds):
    env = {
        **os.environ,
        "RUNNER_TEMP": str(tmp_path),
        "ARTIFACT": "coverage-3.12-5",
        "ATTEMPT": "1",
        "ATTEMPT_SECONDS": str(seconds),
        "UPLOAD_PROCESS": f"{tmp_path.name}/upload-artifact/[^ ]*/dist/upload/index\\.js",
    }
    return subprocess.run(
        ["bash", str(_UPLOAD_SCRIPTS / "watchdog.sh"), action], env=env, capture_output=True, text=True, timeout=30
    )


@pytest.mark.wall_clock
def test_a_stalled_upload_attempt_is_ended_at_its_bound(tmp_path):
    upload = subprocess.Popen(
        ["bash", "-c", f'exec -a "{tmp_path.name}/upload-artifact/v4/dist/upload/index.js" sleep 300']
    )
    started = time.monotonic()
    try:
        assert _watchdog(tmp_path, "arm", 1).returncode == 0
        assert upload.wait(timeout=20) == -15
        assert time.monotonic() - started < 15
    finally:
        upload.kill()
        released = _watchdog(tmp_path, "disarm", 1)
    assert released.returncode == 0
    assert "::warning title=Retried upload::Attempt 1 to upload coverage-3.12-5 exceeded 1s and was ended." in (
        released.stdout
    )


def test_an_attempt_that_ends_in_time_releases_its_watchdog_quietly(tmp_path):
    assert _watchdog(tmp_path, "arm", 300).returncode == 0
    [pid] = [int(p.read_text()) for p in tmp_path.glob("retry-upload-*-1.pid")]
    deadline = time.monotonic() + 10
    while not (children := subprocess.run(["pgrep", "-P", str(pid)], capture_output=True, text=True).stdout.split()):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    released = _watchdog(tmp_path, "disarm", 300)
    assert released.returncode == 0
    assert released.stdout == ""
    assert not list(tmp_path.glob("retry-upload-*"))
    deadline = time.monotonic() + 10
    while any(map(_alive, [pid, *map(int, children)])) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not any(map(_alive, [pid, *map(int, children)]))


def _alive(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state not in ("Z", "X")


@pytest.mark.parametrize(
    "job, name, given",
    [
        (
            "split",
            "Upload the chosen durations",
            {
                "name": "split-${{ matrix.python-version }}",
                "path": ".test_durations\ndurations.sha256\nqueue-plan.txt\n",
                "include-hidden-files": True,
                "if-no-files-found": "error",
                "retention-days": 7,
            },
        ),
        (
            "unit",
            "Upload durations",
            {
                "name": "durations-${{ matrix.python-version }}-${{ matrix.shard }}",
                "path": "durations.json\ncpu.json\ncpu.jsonl\nleg-evidence/\ndurations.sha256\nelapsed.json\n",
                "after-cancel": "true",
                "retention-days": 14,
            },
        ),
        (
            "unit",
            "Upload the flake report",
            {
                "name": "flakes-${{ matrix.python-version }}-${{ matrix.shard }}",
                "path": "flakes.jsonl",
                "if-no-files-found": "error",
                "retention-days": 14,
            },
        ),
        (
            "refresh-durations",
            "Publish merged durations",
            {
                "name": "durations-merged",
                "path": ".test_durations*",
                "include-hidden-files": True,
                "retention-days": 14,
            },
        ),
    ],
)
def test_the_durations_uploads_retry_in_place(job: str, name: str, given: dict[str, object]) -> None:
    step = next(s for s in _steps(job) if s.get("name") == name)
    assert step["uses"] == _RETRY_UPLOAD
    assert step["with"] == given


def test_the_select_tested_tree_upload_retries_from_the_protected_checkout():
    steps = _steps("select")
    [checkout] = [s for s in steps if s.get("with", {}).get("path") == "provenance-grader"]
    [publish] = [s for s in steps if s.get("name") == "Publish protected tested tree evidence"]
    assert steps.index(checkout) < steps.index(publish)
    assert publish["uses"] == f"./{checkout['with']['path']}/{_RETRY_UPLOAD.removeprefix('./')}"
    assert publish["with"] == {
        "name": "required-tree-${{ github.run_attempt }}",
        "path": "${{ runner.temp }}/provenance.json",
        "if-no-files-found": "error",
        "retention-days": 7,
    }


def _deploys(workflow, job):
    granted = job.get("permissions", workflow.get("permissions")) or {}
    oidc = granted == "write-all" or (isinstance(granted, dict) and granted.get("id-token") == "write")
    return "environment" in job or oidc


def _retries(job):
    called = job.get("uses", "")
    if called.startswith("./.github/workflows/"):
        return any(_retries(inner) for inner in yaml.safe_load((_ROOT / called).read_text())["jobs"].values())
    return any(_step_retries(step) for step in job.get("steps", []))


def _step_retries(step):
    action = step.get("uses", "").replace("./.workflow-revision/", "./", 1)
    if action.rstrip("/") == _RETRY:
        return True
    if not action.startswith("./.github/actions/"):
        return False
    return any(
        _step_retries(inner) for inner in yaml.safe_load((_ROOT / action / "action.yml").read_text())["runs"]["steps"]
    )


def test_no_job_with_an_environment_or_oidc_grant_retries():
    deploying = 0
    for path in sorted((_ROOT / ".github/workflows").glob("*.y*ml")):
        workflow = yaml.safe_load(path.read_text())
        for name, job in workflow["jobs"].items():
            if _deploys(workflow, job):
                deploying += 1
                assert not _retries(job), f"{path.name} {name}"
    assert deploying >= 3


def test_the_guard_sees_a_retry_behind_a_reusable_workflow_or_a_composite_action():
    assert _retries({"uses": "./.github/workflows/test.yml"})
    assert _step_retries({"uses": f"{_RETRY}/"})
    assert not _retries({"steps": [{"uses": "./.github/actions/browser-cache"}]})
    assert _deploys({"permissions": "write-all"}, {})
    assert _deploys({}, {"environment": "pypi"})
    assert _deploys({}, {"permissions": {"id-token": "write"}})
    assert _deploys({"permissions": {"id-token": "write"}}, {})
    assert not _deploys({"permissions": {"id-token": "write"}}, {"permissions": {}})
    assert not _deploys({"permissions": {"id-token": "write"}}, {"permissions": {"contents": "read"}})
