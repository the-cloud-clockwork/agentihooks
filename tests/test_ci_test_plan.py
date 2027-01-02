import gc
import hashlib
import io
import json
import runpy
import subprocess
import sys
import threading
import zipfile
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import pytest

from scripts import ci_test_plan, dep_manifest

REPOSITORY = "the-cloud-clockwork/agentihooks"
HEAD = "a" * 40
ACTIONS = f"repos/{REPOSITORY}/actions"
LATER = "2026-10-17T00:00:00Z"

pytestmark = pytest.mark.unit


@pytest.fixture
def no_checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Plan from a folder outside git, which refuses a made up commit at once; the gate's clone takes seconds to."""
    monkeypatch.chdir(tmp_path)


def _run(run_id, **changes):
    return {
        "id": run_id,
        "run_attempt": 1,
        "event": "push",
        "head_branch": "dev",
        "head_sha": f"{run_id:040d}",
        "status": "completed",
        "updated_at": f"2026-10-16T22:{run_id:02d}:00Z",
        "path": ".github/workflows/test.yml",
        "repository": {"full_name": REPOSITORY},
        **changes,
    }


def _zip(manifest):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
    return buffer.getvalue()


def _github(
    monkeypatch: pytest.MonkeyPatch,
    runs: list[dict[str, Any]],
    *,
    manifests: Mapping[int, dict[str, Any]],
    failed: Collection[tuple[int, str]] = (),
    uncovered: Collection[int] = (),
    fillers: Mapping[int, int] | None = None,
    copied: Mapping[int, str] | None = None,
) -> None:
    listing = f"{ACTIONS}/workflows/test.yml/runs?branch=dev&status=completed&per_page=10"

    def api(endpoint: str) -> bytes:
        if endpoint.startswith(listing):
            page = int(endpoint.removeprefix(listing).removeprefix("&page=") or 1)
            return json.dumps({"workflow_runs": runs[(page - 1) * 10 : page * 10]}).encode()
        assert endpoint.startswith(f"{ACTIONS}/")
        path, _, query = endpoint.partition("?")
        if path.endswith("/artifacts"):
            run_id = int(path.split("/runs/")[1].split("/")[0])
            kept = [{"id": run_id, "name": "dep-manifest", "expired": False}] if run_id in manifests else []
            kept += [
                {"id": 0, "name": name, "expired": run_id in uncovered and name == "coverage-3.12-12"}
                for name in sorted(ci_test_plan.COVERAGE)
            ]
            crowd = [{"id": 0, "name": f"filler-{n}", "expired": False} for n in range((fillers or {}).get(run_id, 0))]
            listed = [{"id": 0, "name": "durations-merged", "expired": False}, *crowd, *kept]
            fields = parse_qs(query)
            size = min(int(fields["per_page"][0]), 100)
            start = (int(fields.get("page", ["1"])[0]) - 1) * size
            return json.dumps({"total_count": len(listed), "artifacts": listed[start : start + size]}).encode()
        assert endpoint.endswith("/zip")
        return _zip(manifests[int(endpoint.split("/artifacts/")[1].split("/")[0])])

    def jobs(endpoint, size=None):
        assert endpoint.startswith(f"{ACTIONS}/runs/") and endpoint.endswith("/attempts/1/jobs")
        run_id = int(endpoint.split("/runs/")[1].split("/")[0])
        if conclusion := (copied or {}).get(run_id):
            return [{"name": ci_test_plan.COPY_JOB, "conclusion": conclusion}]
        return [
            {"name": name, "conclusion": "failure" if (run_id, name) in failed else "success"}
            for name in sorted(ci_test_plan.UNIT_JOBS)
        ]

    monkeypatch.setattr(ci_test_plan, "_api", api)
    monkeypatch.setattr(ci_test_plan, "read_jobs", jobs)


def _manifest(run_id):
    return {
        "commit": f"{run_id:040d}",
        "units": ["hooks/a.py::a"],
        "tests": {"tests/test_a.py::test_a": {"units": [0], "files": [], "escapes": False}},
    }


def test_the_api_reads_through_gh_and_fails_on_an_error(monkeypatch):
    calls = []

    def run(*args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args[0], 0, stdout=b"{}")

    monkeypatch.setattr(ci_test_plan.subprocess, "run", run)
    assert ci_test_plan._api("repos/x") == b"{}"
    assert calls == [
        (
            (["gh", "api", "repos/x", "--include"],),
            {"capture_output": True, "check": True, "timeout": 60, "text": False},
        )
    ]


@pytest.mark.feature("dev-push-keeps-the-coverage-record")
def test_a_record_download_gets_the_time_a_slow_runner_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[object] = []

    def run(*args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        limits.append(kwargs["timeout"])
        return subprocess.CompletedProcess(args[0], 0, stdout=b"{}")

    from scripts.ci_record_download import Transfer

    monkeypatch.setattr(Transfer, "run", lambda self, *args, **kwargs: run(*args, **kwargs))
    ci_test_plan._api(f"{ACTIONS}/artifacts/1/zip")
    assert limits == [ci_test_plan.RECORD_S]
    assert ci_test_plan.RECORD_S >= 27_339_511 / 350_000


@pytest.mark.feature("ci-select-reuse-download-failure")
@pytest.mark.parametrize(
    "message", ["HTTP 403: Resource not accessible by integration", "HTTP 404: Not Found", "HTTP 502: Bad Gateway", ""]
)
def test_a_failed_record_download_names_the_github_error_and_runs_every_test(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], message: str
) -> None:
    download = ci_test_plan._api
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    api = ci_test_plan._api

    def fetch(endpoint: str) -> bytes:
        return download(endpoint) if endpoint.endswith("/zip") else api(endpoint)

    def fail(command: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if not message:
            raise subprocess.TimeoutExpired(command, 60)
        raise subprocess.CalledProcessError(1, command, stderr=message.encode())

    monkeypatch.setattr(ci_test_plan, "_api", fetch)
    from scripts.ci_record_download import Transfer

    monkeypatch.setattr(Transfer, "run", lambda self, *args, **kwargs: fail(*args, **kwargs))
    monkeypatch.setattr(ci_test_plan.time, "sleep", lambda seconds: None)
    out = tmp_path / "reused-tests.json"
    assert ci_test_plan.main(["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--out", str(out)]) == 0
    captured = capsys.readouterr()
    assert message in captured.err
    assert "No test record" in captured.out
    assert not out.exists()


_real_api = ci_test_plan._api


def _flaky_gh(
    monkeypatch: pytest.MonkeyPatch, failures: int, message: str = "gh: Bad Gateway (HTTP 502)"
) -> tuple[list[str], list[float]]:
    from scripts.ci_record_download import Transfer

    fake, calls, waits = ci_test_plan._api, [], []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(command[2])
        if len(calls) <= failures:
            raise subprocess.CalledProcessError(1, command, stderr=message.encode())
        return subprocess.CompletedProcess(command, 0, stdout=fake(command[2]))

    monkeypatch.setattr(ci_test_plan, "_api", _real_api)
    monkeypatch.setattr(ci_test_plan.subprocess, "run", run)
    monkeypatch.setattr(Transfer, "run", lambda self, *args, **kwargs: run(*args, **kwargs))
    monkeypatch.setattr(ci_test_plan.time, "sleep", waits.append)
    return calls, waits


def test_a_server_error_listing_dev_push_runs_is_retried_and_the_planner_finishes(monkeypatch, capsys):
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    calls, waits = _flaky_gh(monkeypatch, 1)
    run, _ = ci_test_plan.find_record(REPOSITORY, LATER)
    assert run["id"] == 1
    assert calls[0] == calls[1] and "/workflows/test.yml/runs?" in calls[0]
    assert waits == [ci_test_plan.SERVER_BACKOFF]
    assert "HTTP 502" in capsys.readouterr().err


def test_server_errors_back_off_longer_each_attempt_and_stay_red_when_retries_run_out(monkeypatch):
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    calls, waits = _flaky_gh(monkeypatch, ci_test_plan.SERVER_ATTEMPTS)
    with pytest.raises(subprocess.CalledProcessError):
        ci_test_plan.find_record(REPOSITORY, LATER)
    assert len(calls) == ci_test_plan.SERVER_ATTEMPTS
    assert waits == [ci_test_plan.SERVER_BACKOFF * 2**attempt for attempt in range(ci_test_plan.SERVER_ATTEMPTS - 1)]


@pytest.mark.parametrize("message", ["gh: Not Found (HTTP 404)", "gh: Resource not accessible (HTTP 403)"])
def test_a_client_error_is_not_retried(monkeypatch, message):
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    calls, waits = _flaky_gh(monkeypatch, 1, message)
    with pytest.raises(subprocess.CalledProcessError):
        ci_test_plan.find_record(REPOSITORY, LATER)
    assert len(calls) == 1
    assert waits == []


def test_the_newest_dev_run_whose_unit_shards_passed_and_kept_a_manifest_is_the_record(monkeypatch):
    runs = [_run(4, event="merge_group"), _run(3), _run(2), _run(1)]
    _github(monkeypatch, runs, manifests={2: _manifest(2), 1: _manifest(1)}, failed={(2, "unit (3.12, 4)")})
    run, manifest = ci_test_plan.find_record(REPOSITORY, LATER)
    assert run["id"] == 1
    assert manifest["commit"] == f"{1:040d}"


@pytest.mark.feature("measured-dev-run-may-have-copied-its-units")
@pytest.mark.parametrize(("conclusion", "record"), [("success", 2), ("failure", 1)])
def test_a_dev_run_that_copied_its_queue_units_in_one_job_is_a_record_only_when_the_copy_passed(
    monkeypatch, conclusion, record
):
    runs = [_run(2), _run(1)]
    _github(monkeypatch, runs, manifests={2: _manifest(2), 1: _manifest(1)}, copied={2: conclusion})
    found = ci_test_plan.find_record(REPOSITORY, LATER)
    assert found is not None
    assert found[0]["id"] == record


def test_a_record_reads_all_jobs_of_its_run_in_one_request(monkeypatch):
    from scripts.ci_budget import jobs as listing

    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    monkeypatch.setattr(ci_test_plan, "read_jobs", listing.read_jobs)
    rows = [{"name": name, "conclusion": "success"} for name in sorted(ci_test_plan.UNIT_JOBS)]
    rows += [{"name": f"gate {index}", "conclusion": "success"} for index in range(60)]
    requests = []

    def run(command, **kwargs):
        endpoint = command[2]
        query = dict(item.split("=") for item in endpoint.partition("?")[2].split("&"))
        size, page = int(query["per_page"]), int(query["page"])
        requests.append(endpoint)
        return subprocess.CompletedProcess(command, 0, json.dumps({"jobs": rows[(page - 1) * size : page * size]}), "")

    monkeypatch.setattr(listing.subprocess, "run", run)
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1
    assert len(requests) == 1


def test_the_candidate_runs_list_their_artifacts_at_the_same_time(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [_run(n) for n in range(ci_test_plan.CANDIDATES, 0, -1)]
    _github(monkeypatch, runs, manifests={1: _manifest(1)})
    api = ci_test_plan._api
    listings = threading.Barrier(len(runs), timeout=10)

    def concurrent(endpoint: str) -> bytes:
        if "/artifacts?" in endpoint:
            listings.wait()
        return api(endpoint)

    monkeypatch.setattr(ci_test_plan, "_api", concurrent)
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1


def test_the_lookup_pool_holds_one_worker_per_candidate_run(monkeypatch):
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    sizes = []
    pool = ci_test_plan.ThreadPoolExecutor

    def sized(max_workers=None):
        sizes.append(max_workers)
        return pool(max_workers=max_workers)

    monkeypatch.setattr(ci_test_plan, "ThreadPoolExecutor", sized)
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1
    assert sizes == [ci_test_plan.CANDIDATES]


def test_a_record_downloads_while_its_jobs_are_read(monkeypatch):
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    api, jobs = ci_test_plan._api, ci_test_plan.read_jobs
    both = threading.Barrier(2, timeout=10)

    def download(endpoint):
        if endpoint.endswith("/zip"):
            both.wait()
        return api(endpoint)

    def listing(endpoint, size=None):
        both.wait()
        return jobs(endpoint, size)

    monkeypatch.setattr(ci_test_plan, "_api", download)
    monkeypatch.setattr(ci_test_plan, "read_jobs", listing)
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1


def test_a_run_whose_unit_shards_failed_does_not_consume_its_download(monkeypatch):
    _github(
        monkeypatch, [_run(2), _run(1)], manifests={2: _manifest(2), 1: _manifest(1)}, failed={(2, "unit (3.12, 4)")}
    )
    api = ci_test_plan._api
    monkeypatch.setattr(
        ci_test_plan, "_api", lambda endpoint: b"broken" if endpoint.endswith("/2/zip") else api(endpoint)
    )
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1


def test_a_skipped_run_whose_download_fails_does_not_stop_the_lookup(monkeypatch):
    _github(
        monkeypatch, [_run(2), _run(1)], manifests={2: _manifest(2), 1: _manifest(1)}, failed={(2, "unit (3.12, 4)")}
    )
    api = ci_test_plan._api

    def fail(endpoint):
        if endpoint.endswith("/artifacts/2/zip"):
            raise subprocess.CalledProcessError(1, ["gh"])
        return api(endpoint)

    monkeypatch.setattr(ci_test_plan, "_api", fail)
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1


@pytest.mark.feature("ci-select-reuse-download-failure")
@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired(["gh"], 60), subprocess.CalledProcessError(1, ["gh"])],
    ids=["timeout", "failure"],
)
def test_a_failed_download_of_every_run_counts_as_no_record(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: subprocess.SubprocessError
) -> None:
    _github(monkeypatch, [_run(2), _run(1)], manifests={2: _manifest(2), 1: _manifest(1)})
    api = ci_test_plan._api

    def fail(endpoint: str) -> bytes:
        if endpoint.endswith("/zip"):
            raise error
        return api(endpoint)

    monkeypatch.setattr(ci_test_plan, "_api", fail)
    assert ci_test_plan.find_record(REPOSITORY, LATER) is None
    out = capsys.readouterr().out
    assert f"Dev run 2 manifest download failed: {error}\n" in out
    assert f"Dev run 1 manifest download failed: {error}\n" in out
    assert ": 2 kept no manifest or shard coverage, 0 failed unit shards" in out


@pytest.mark.feature("ci-select-reuse-download-failure")
@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired(["gh"], 60), subprocess.CalledProcessError(1, ["gh"])],
    ids=["timeout", "failure"],
)
def test_a_failed_download_of_a_newer_run_moves_on_to_an_older_record(
    monkeypatch: pytest.MonkeyPatch, error: subprocess.SubprocessError
) -> None:
    _github(monkeypatch, [_run(2), _run(1)], manifests={2: _manifest(2), 1: _manifest(1)})
    api = ci_test_plan._api

    def fail(endpoint: str) -> bytes:
        if endpoint.endswith("/artifacts/2/zip"):
            raise error
        return api(endpoint)

    monkeypatch.setattr(ci_test_plan, "_api", fail)
    found = ci_test_plan.find_record(REPOSITORY, LATER)
    assert found is not None
    assert found[0]["id"] == 1


def test_every_interpreter_leg_ignores_dev_runs_that_finished_after_its_run_started(monkeypatch):
    _github(monkeypatch, [_run(3), _run(1)], manifests={3: _manifest(3), 1: _manifest(1)})
    assert ci_test_plan.find_record(REPOSITORY, "2026-10-16T22:02:00Z")[0]["id"] == 1
    assert ci_test_plan.find_record(REPOSITORY, "2026-10-16T22:03:00Z")[0]["id"] == 3


@pytest.mark.parametrize(
    "field,value",
    [("event", "merge_group"), ("head_branch", "feature"), ("path", ".github/workflows/proofs.yml")],
)
def test_runs_that_are_not_dev_pushes_of_the_tests_workflow_are_no_record(monkeypatch, field, value):
    _github(monkeypatch, [_run(1, **{field: value})], manifests={1: _manifest(1)})
    assert ci_test_plan.find_record(REPOSITORY, LATER) is None


def test_a_gate_run_on_dev_is_a_record(monkeypatch: pytest.MonkeyPatch) -> None:
    _github(monkeypatch, [_run(1, event="workflow_dispatch")], manifests={1: _manifest(1)})
    found = ci_test_plan.find_record(REPOSITORY, LATER)
    assert found is not None
    assert found[0]["id"] == 1


def test_a_manifest_for_another_commit_is_skipped_for_an_older_record(monkeypatch, capsys):
    _github(monkeypatch, [_run(2), _run(1)], manifests={2: _manifest(9), 1: _manifest(1)})
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1
    assert capsys.readouterr().out == f"Dev run 2 recorded a manifest for {9:040d}, not {2:040d}\n"


def test_a_record_whose_shard_coverage_expired_is_skipped(monkeypatch):
    _github(monkeypatch, [_run(2), _run(1)], manifests={2: _manifest(2), 1: _manifest(1)}, uncovered={2})
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1


def _counted(monkeypatch):
    api, jobs = ci_test_plan._api, ci_test_plan.read_jobs
    requests = []

    def fetch(endpoint):
        requests.append(endpoint)
        return api(endpoint)

    def listing(endpoint, size=None):
        requests.append(endpoint)
        return jobs(endpoint, size)

    monkeypatch.setattr(ci_test_plan, "_api", fetch)
    monkeypatch.setattr(ci_test_plan, "read_jobs", listing)
    return requests


def test_a_usable_record_older_than_ten_cancelled_runs_is_found(monkeypatch):
    _github(
        monkeypatch,
        [_run(n, conclusion="cancelled") for n in range(25, 1, -1)] + [_run(1)],
        manifests={1: _manifest(1)},
    )
    requests = _counted(monkeypatch)
    run, manifest = ci_test_plan.find_record(REPOSITORY, LATER)
    assert run["id"] == 1
    assert manifest == _manifest(1)
    assert [endpoint for endpoint in requests if endpoint.endswith("/zip")] == [f"{ACTIONS}/artifacts/1/zip"]
    assert [endpoint.rpartition("&")[2] for endpoint in requests if "/workflows/" in endpoint] == [
        "page=1",
        "page=2",
        "page=3",
    ]


@pytest.mark.feature("gate-readers-know-reservation")
def test_skipped_first_attempts_before_the_record_spend_no_artifact_request(monkeypatch: pytest.MonkeyPatch) -> None:
    held = [_run(number, event="workflow_dispatch", conclusion="skipped") for number in range(25, 1, -1)]
    _github(monkeypatch, [*held, _run(1, event="workflow_dispatch", run_attempt=1)], manifests={1: _manifest(1)})
    requests = _counted(monkeypatch)
    found = ci_test_plan.find_record(REPOSITORY, LATER)
    assert found is not None
    assert found[0]["id"] == 1
    listed = [endpoint.partition("?")[0] for endpoint in requests if "/artifacts?" in endpoint]
    assert listed == [f"{ACTIONS}/runs/1/artifacts"]


@pytest.mark.feature("dev-push-keeps-the-coverage-record")
def test_a_record_an_earlier_job_left_is_not_downloaded_again(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DEP_RECORDS", str(tmp_path / "records"))
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    requests = _counted(monkeypatch)
    first = ci_test_plan.find_record(REPOSITORY, LATER)
    second = ci_test_plan.find_record(REPOSITORY, LATER)
    assert first is not None and first == second
    assert first[1] == _manifest(1)
    assert [endpoint for endpoint in requests if endpoint.endswith("/zip")] == [f"{ACTIONS}/artifacts/1/zip"]
    assert [path.name for path in (tmp_path / "records").iterdir()] == ["1.zip"]


def test_the_search_stops_at_its_request_budget_and_reports_every_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _github(monkeypatch, [_run(n) for n in range(200, 0, -1)], manifests={})
    requests = _counted(monkeypatch)
    assert ci_test_plan.find_record(REPOSITORY, LATER) is None
    assert len(requests) == 66 <= ci_test_plan.REQUESTS
    assert capsys.readouterr().out == (
        "Searched 60 dev push runs in 66 of 100 GitHub requests, request budget exhausted:"
        " 60 kept no manifest or shard coverage, 0 failed unit shards, 0 recorded another commit\n"
    )


def test_the_budget_holds_when_every_candidate_reads_its_jobs_and_download(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = [_run(n) for n in range(200, 0, -1)]
    _github(
        monkeypatch,
        runs,
        manifests={run["id"]: _manifest(run["id"]) for run in runs},
        failed={(run["id"], "unit (3.12, 4)") for run in runs},
    )
    requests = _counted(monkeypatch)
    assert ci_test_plan.find_record(REPOSITORY, LATER) is None
    assert len(requests) == 62 <= ci_test_plan.REQUESTS
    assert capsys.readouterr().out == (
        "Searched 20 dev push runs in 62 of 100 GitHub requests, request budget exhausted:"
        " 0 kept no manifest or shard coverage, 20 failed unit shards, 0 recorded another commit\n"
    )


def test_a_page_whose_worst_case_exactly_fills_the_budget_is_still_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    runs = [_run(n) for n in range(200, 0, -1)]
    costly = [run["id"] for run in runs[:13]]
    _github(
        monkeypatch,
        runs,
        manifests={n: _manifest(n) for n in costly},
        failed={(n, "unit (3.12, 4)") for n in costly},
    )
    requests = _counted(monkeypatch)
    assert ci_test_plan.find_record(REPOSITORY, LATER) is None
    assert len(requests) == 70
    assert capsys.readouterr().out == (
        "Searched 40 dev push runs in 70 of 100 GitHub requests, request budget exhausted:"
        " 27 kept no manifest or shard coverage, 13 failed unit shards, 0 recorded another commit\n"
    )


def test_the_search_ends_when_no_older_runs_remain(monkeypatch, capsys):
    _github(monkeypatch, [_run(n) for n in range(15, 0, -1)], manifests={})
    requests = _counted(monkeypatch)
    assert ci_test_plan.find_record(REPOSITORY, LATER) is None
    assert len(requests) == 17
    assert capsys.readouterr().out == (
        "Searched 15 dev push runs in 17 of 100 GitHub requests, no older dev push runs:"
        " 15 kept no manifest or shard coverage, 0 failed unit shards, 0 recorded another commit\n"
    )


def test_records_for_other_commits_are_skipped_across_pages(monkeypatch, capsys):
    runs = [_run(n) for n in range(13, 0, -1)]
    _github(monkeypatch, runs, manifests={**{n: _manifest(99) for n in range(13, 1, -1)}, 1: _manifest(1)})
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1
    assert capsys.readouterr().out == "".join(
        f"Dev run {n} recorded a manifest for {99:040d}, not {n:040d}\n" for n in range(13, 1, -1)
    )


def test_records_only_for_other_commits_report_each_one(monkeypatch, capsys):
    _github(monkeypatch, [_run(2), _run(1)], manifests={2: _manifest(9), 1: _manifest(8)})
    assert ci_test_plan.find_record(REPOSITORY, LATER) is None
    assert capsys.readouterr().out.splitlines()[-1] == (
        "Searched 2 dev push runs in 7 of 100 GitHub requests, no older dev push runs:"
        " 0 kept no manifest or shard coverage, 0 failed unit shards, 2 recorded another commit"
    )


def test_a_failed_listing_of_an_older_page_stays_red(monkeypatch):
    _github(monkeypatch, [_run(n) for n in range(20, 0, -1)], manifests={1: _manifest(1)})
    api = ci_test_plan._api

    def fail(endpoint):
        if endpoint.endswith("&page=2"):
            raise subprocess.CalledProcessError(1, ["gh"])
        return api(endpoint)

    monkeypatch.setattr(ci_test_plan, "_api", fail)
    with pytest.raises(subprocess.CalledProcessError):
        ci_test_plan.find_record(REPOSITORY, LATER)


def test_a_run_shifted_onto_the_next_page_is_read_once(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [_run(n) for n in range(20, 10, -1)] + [_run(n) for n in range(11, 0, -1)]
    _github(monkeypatch, runs, manifests={1: _manifest(1)})
    requests = _counted(monkeypatch)
    assert ci_test_plan.find_record(REPOSITORY, LATER)[0]["id"] == 1
    assert sum(endpoint.startswith(f"{ACTIONS}/runs/11/artifacts?") for endpoint in requests) == 1


def test_a_missing_record_plans_a_full_run(monkeypatch, tmp_path, capsys):
    _github(monkeypatch, [_run(1)], manifests={})
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    out = tmp_path / "reused-tests.json"
    assert ci_test_plan.main(["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--out", str(out)]) == 0
    assert not out.exists()
    assert output.read_text() == "reused=0\nrun=\ncommit=\n"
    assert capsys.readouterr().out.splitlines()[-1] == (
        "::notice title=No test record::No dev push run with passed unit shards kept a dependency manifest;"
        " every test runs."
    )


@pytest.mark.parametrize(
    ("content", "zipped"),
    [
        (b"", False),
        (b"not a zip", False),
        (b"{}", "corrupt-deflate"),
        (b"", True),
        (b"{", True),
        (bytes([255]), True),
        (b"[]", True),
        (b"{}", True),
        (json.dumps({**_manifest(1), "tests": {}}).encode(), True),
        (json.dumps({**_manifest(1), "tests": []}).encode(), True),
        (json.dumps({**_manifest(1), "units": {}}).encode(), True),
        (json.dumps({**_manifest(1), "tests": {"test": {}}}).encode(), True),
        (json.dumps({**_manifest(1), "tests": {"test": None}}).encode(), True),
        (
            json.dumps({**_manifest(1), "tests": {"test": {"units": [0], "files": None, "escapes": False}}}).encode(),
            True,
        ),
        (json.dumps({**_manifest(1), "tests": {"test": {"units": [0], "files": [], "escapes": None}}}).encode(), True),
        (
            json.dumps({**_manifest(1), "tests": {"test": {"units": [-1], "files": [], "escapes": False}}}).encode(),
            True,
        ),
        (json.dumps({**_manifest(1), "tests": {"test": {"units": [1], "files": [], "escapes": False}}}).encode(), True),
        (
            json.dumps({**_manifest(1), "tests": {"test": {"units": [True], "files": [], "escapes": False}}}).encode(),
            True,
        ),
        (
            json.dumps({**_manifest(1), "tests": {"test": {"units": [0.0], "files": [], "escapes": False}}}).encode(),
            True,
        ),
    ],
    ids=[
        "empty-download",
        "corrupt-zip",
        "corrupt-deflate",
        "empty-json",
        "corrupt-json",
        "invalid-encoding",
        "non-object",
        "missing-fields",
        "empty-tests",
        "wrong-tests",
        "wrong-units",
        "wrong-test",
        "non-object-test",
        "wrong-files",
        "wrong-escapes",
        "negative-unit",
        "unit-out-of-range",
        "boolean-unit",
        "float-unit",
    ],
)
@pytest.mark.usefixtures("no_checkout")
def test_an_unusable_download_runs_every_test_and_names_its_own_fallback(
    monkeypatch, tmp_path, capsys, content, zipped
):
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    api = ci_test_plan._api
    buffer = io.BytesIO()
    if zipped:
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("manifest.json", content)
    payload = buffer.getvalue() if zipped else content
    if zipped == "corrupt-deflate":
        offset = 30 + len("manifest.json")
        payload = payload[:offset] + bytes([7]) + payload[offset + 1 :]
    monkeypatch.setattr(ci_test_plan, "_api", lambda endpoint: payload if endpoint.endswith("/zip") else api(endpoint))
    monkeypatch.setattr(
        ci_test_plan.dep_manifest, "changes", lambda *args: pytest.fail("Unusable records cannot plan reuse")
    )
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    out = tmp_path / "reused-tests.json"
    assert ci_test_plan.main(["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--out", str(out)]) == 0
    assert not out.exists()
    assert output.read_text() == "reused=0\nrun=\ncommit=\n"
    report = capsys.readouterr().out
    assert "Unusable test record" in report
    assert "Dev run 1" in report
    assert "every test runs" in report
    assert "No test record" not in report
    if not zipped:
        reason = "File is not a zip file"
    elif zipped == "corrupt-deflate":
        reason = "Error -3 while decompressing data: invalid block type"
    elif content == b"":
        reason = "Expecting value: line 1 column 1 (char 0)"
    elif content == b"{":
        reason = "Expecting property name enclosed in double quotes: line 1 column 2 (char 1)"
    elif content == bytes([255]):
        reason = "'utf-8' codec can't decode byte 0xff in position 0: invalid start byte"
    else:
        reason = "dependency manifest schema is invalid or empty"
    assert report == f"::warning title=Unusable test record::Dev run 1: {reason}; every test runs.\n"


@pytest.mark.parametrize("cause", [None, ".github/workflows/test.yml"])
@pytest.mark.usefixtures("no_checkout")
def test_a_record_plans_the_unchanged_tests(monkeypatch, tmp_path, capsys, cause):
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    seen = []
    changed = [(cause, None, None)] if cause else []
    monkeypatch.setattr(
        ci_test_plan.dep_manifest, "changes", lambda repo, base, head: seen.append((repo, base, head)) or changed
    )
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    out = tmp_path / "reused-tests.json"
    assert ci_test_plan.main(["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--out", str(out)]) == 0
    assert seen == [(Path.cwd(), f"{1:040d}", HEAD)]
    assert isinstance(seen[0][0], Path)
    plan = json.loads(out.read_text())
    assert plan["run"] == "1"
    if cause:
        assert plan["tests"] == []
        assert output.read_text() == f"reused=0\nrun=1\ncommit={1:040d}\n"
        assert capsys.readouterr().out == f"Dev run 1 on {1:040d}: 1 of 1 tests invalidated by {cause}, 0 reused\n"
    else:
        assert plan["tests"] == ["tests/test_a.py::test_a"]
        assert output.read_text() == f"reused=1\nrun=1\ncommit={1:040d}\n"
        assert capsys.readouterr().out == f"Dev run 1 on {1:040d}: 0 of 1 tests invalidated, 1 reused\n"


@pytest.mark.feature("dep-follows-the-file-type-table")
@pytest.mark.parametrize("now", ["same", "other", None])
@pytest.mark.usefixtures("no_checkout")
def test_a_test_that_read_the_file_type_table_is_reused_only_while_the_table_is_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, now: str | None
) -> None:
    table, manifest = tmp_path / "mime.types", _manifest(1)
    manifest["tests"]["tests/test_a.py::test_a"]["files"] = [f"{table}@{hashlib.sha256(b'same').hexdigest()}"]
    if now:
        table.write_text(now)
    _github(monkeypatch, [_run(1)], manifests={1: manifest})
    monkeypatch.setattr(ci_test_plan.dep_manifest, "changes", lambda repo, base, head: [])
    out = tmp_path / "reused-tests.json"
    assert ci_test_plan.main(["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--out", str(out)]) == 0
    assert json.loads(out.read_text())["tests"] == (["tests/test_a.py::test_a"] if now == "same" else [])


def _driven_clock(monkeypatch: pytest.MonkeyPatch) -> Callable[[float, Any], Callable[..., Any]]:
    """A clock that stands still but for the calls made by the function this returns: each takes its seconds."""
    now = [100.0]
    monkeypatch.setattr(ci_test_plan.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(ci_test_plan.os, "sched_getaffinity", lambda pid: {0, 1, 2, 3})

    def taking(seconds: float, answer: Any) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            now[0] += seconds
            return answer(*args, **kwargs) if callable(answer) else answer

        return call

    return taking


@pytest.mark.feature("test-planner-names-its-seconds")
def test_the_planner_prints_the_seconds_of_each_step_and_they_add_up_to_the_whole(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    taking = _driven_clock(monkeypatch)
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    listing = f"{ACTIONS}/workflows/"
    api = ci_test_plan._api
    slow = taking(1, api)
    monkeypatch.setattr(ci_test_plan, "_api", lambda path: slow(path) if path.startswith(listing) else api(path))
    monkeypatch.setattr(ci_test_plan, "_in_history", taking(2, True))
    monkeypatch.setattr(ci_test_plan, "_artifacts", taking(3, ci_test_plan._artifacts))
    monkeypatch.setattr(ci_test_plan.dep_manifest, "global_change", taking(4, None))
    monkeypatch.setattr(ci_test_plan, "read_jobs", taking(10, ci_test_plan.read_jobs))
    listed, ended, download = threading.Event(), ci_test_plan.Steps.ended, taking(5, _zip(_manifest(1)))

    def told(self: ci_test_plan.Steps, name: str) -> None:
        ended(self, name)
        if name == "read the jobs of a run":
            listed.set()

    def downloaded(*args: Any) -> bytes:
        assert listed.wait(10)
        return download(*args)

    monkeypatch.setattr(ci_test_plan.Steps, "ended", told)
    monkeypatch.setattr(ci_test_plan, "_record", downloaded)
    monkeypatch.setattr(ci_test_plan, "_manifest", taking(6, _manifest(1)))
    monkeypatch.setattr(ci_test_plan.dep_manifest, "changes", taking(7, []))
    monkeypatch.setattr(ci_test_plan.dep_manifest, "invalidated", taking(8, (set(), None)))
    monkeypatch.setattr(ci_test_plan.dep_names, "readers_at", taking(48.25, set()))
    monkeypatch.setattr(ci_test_plan.dep_manifest, "relisted", taking(9, set()))
    monkeypatch.setattr("scripts.ci_cpu_quota.quota_cpus", lambda: 1.5)
    monkeypatch.setattr(ci_test_plan.rate_limit, "calls", 6)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    out = tmp_path / "reused-tests.json"
    args = ["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--out", str(out)]
    assert ci_test_plan.main(args, gate=True) == 0
    captured = capsys.readouterr()
    assert captured.err.splitlines() == [
        "The test planner spent 1.0 s to list the dev runs",
        "The test planner spent 2.0 s to look for their commits in the history",
        "The test planner spent 3.0 s to list the artifacts of a run",
        "The test planner spent 4.0 s to look for a change that reruns every test",
        "The test planner spent 10.0 s to read the jobs of a run",
        "The test planner spent 5.0 s to wait for the download of its record",
        "The test planner spent 6.0 s to unpack the record",
        "The test planner spent 0.0 s to end the search",
        "The test planner spent 7.0 s to read the changed files",
        "The test planner spent 8.0 s to choose the tests",
        "The test planner spent 48.2 s to read the sources and follow the changed names",
        "The test planner spent 9.0 s to compare the folder listings",
        "The test planner spent 0.0 s to write the plan",
        "The test planner took 103.2 s and saw 4 processors with a limit of 1.5",
        "The test planner made 6 GitHub API calls",
    ]
    assert captured.out == f"Dev run 1 on {1:040d}: 0 of 1 tests invalidated, 1 reused\n"
    assert json.loads(out.read_text())["tests"] == ["tests/test_a.py::test_a"]


@pytest.mark.feature("test-planner-names-its-seconds")
def test_a_plan_without_a_record_prints_the_steps_it_took_and_no_limit_where_there_is_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    taking = _driven_clock(monkeypatch)
    _github(monkeypatch, [], manifests={})
    monkeypatch.setattr(ci_test_plan, "_api", taking(1, ci_test_plan._api))
    monkeypatch.setattr("scripts.ci_cpu_quota.quota_cpus", lambda: None)
    monkeypatch.setattr(ci_test_plan.rate_limit, "calls", 1)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    out = tmp_path / "reused-tests.json"
    assert ci_test_plan.main(["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--out", str(out)]) == 0
    assert capsys.readouterr().err.splitlines() == [
        "The test planner spent 1.0 s to list the dev runs",
        "The test planner spent 0.0 s to look for their commits in the history",
        "The test planner spent 0.0 s to end the search",
        "The test planner spent 0.0 s to write the plan",
        "The test planner took 1.0 s and saw 4 processors",
        "The test planner made 1 GitHub API calls",
    ]


@pytest.mark.feature("test-planner-names-its-seconds")
@pytest.mark.usefixtures("no_checkout")
def test_a_record_that_cannot_be_unpacked_counts_its_seconds_as_unpacking(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(data: bytes) -> dict[str, Any]:
        raise ci_test_plan.UnusableRecord("broken")

    taking = _driven_clock(monkeypatch)
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    monkeypatch.setattr(ci_test_plan, "_manifest", taking(6, broken))
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    out = tmp_path / "reused-tests.json"
    assert ci_test_plan.main(["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--out", str(out)]) == 0
    lines = capsys.readouterr().err.splitlines()
    assert "The test planner spent 6.0 s to unpack the record" in lines
    assert "The test planner spent 0.0 s to end the search" in lines


def test_a_search_for_a_record_outside_the_planner_prints_no_seconds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    assert ci_test_plan.find_record(REPOSITORY, LATER) is not None
    assert capsys.readouterr() == ("", "")


def test_the_repo_flag_names_the_diffed_checkout(monkeypatch, tmp_path):
    _github(monkeypatch, [_run(1)], manifests={1: _manifest(1)})
    seen = []
    monkeypatch.setattr(ci_test_plan.dep_manifest, "changes", lambda repo, base, head: seen.append(repo) or [])
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    args = ["--repository", REPOSITORY, "--head", HEAD, "--before", LATER, "--repo", str(tmp_path)]
    args += ["--out", str(tmp_path / "p.json")]
    assert ci_test_plan.main(args) == 0
    assert seen == [tmp_path]


@pytest.mark.feature("test-plan-stops-once-nothing-is-left")
def test_the_planner_started_as_a_command_runs_without_garbage_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["ci_test_plan"])
    assert gc.isenabled()
    try:
        with pytest.raises(SystemExit):
            runpy.run_path(str(ci_test_plan.__file__), run_name="__main__")
        assert not gc.isenabled()
    finally:
        gc.enable()


@pytest.mark.parametrize("missing", ["--repository", "--head", "--before", "--out"])
def test_every_required_flag_is_required(tmp_path, missing):
    flags = {"--repository": REPOSITORY, "--head": HEAD, "--before": LATER, "--out": str(tmp_path / "p.json")}
    args = [part for flag, value in flags.items() if flag != missing for part in (flag, value)]
    with pytest.raises(SystemExit):
        ci_test_plan.main(args)


@pytest.mark.usefixtures("no_checkout")
def test_the_before_flag_reaches_the_record_lookup(monkeypatch, tmp_path):
    _github(monkeypatch, [_run(3), _run(1)], manifests={3: _manifest(3), 1: _manifest(1)})
    monkeypatch.setattr(ci_test_plan.dep_manifest, "changes", lambda repo, base, head: [])
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    out = tmp_path / "p.json"
    args = ["--repository", REPOSITORY, "--head", HEAD, "--before", "2026-10-16T22:02:00Z", "--out", str(out)]
    assert ci_test_plan.main(args) == 0
    assert json.loads(out.read_text())["run"] == "1"


def _gate_plan(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, commits: dict[int, str], head: str) -> str:
    """The run whose record a gate created before every one of them plans from."""
    runs = [_run(run_id, head_sha=commit) for run_id, commit in commits.items()]
    _github(
        monkeypatch, runs, manifests={run_id: {**_manifest(run_id), "commit": sha} for run_id, sha in commits.items()}
    )
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    out = tmp_path / "p.json"
    args = ["--repository", REPOSITORY, "--head", head, "--before", "2026-10-16T00:00:00Z", "--repo", str(tmp_path)]
    assert ci_test_plan.main([*args, "--out", str(out)], gate=True) == 0
    return str(json.loads(out.read_text())["run"])


@pytest.fixture
def history(tmp_path: Path) -> list[str]:
    """Three commits, each on the one before."""

    def git(*args: str) -> str:
        identity = ["-c", "user.name=ci", "-c", "user.email=ci@example.invalid", "-c", "commit.gpgsign=false"]
        done = subprocess.run(["git", *identity, *args], cwd=tmp_path, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    git("init", "-q")
    commits: list[str] = []
    for step in range(3):
        git("commit", "-q", "--allow-empty", "-m", str(step))
        commits.append(git("rev-parse", "HEAD"))
    return commits


@pytest.mark.feature("gate-readers-know-reservation")
def test_a_gate_reserved_at_the_push_plans_from_a_record_written_after_that(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, history: list[str]
) -> None:
    assert _gate_plan(monkeypatch, tmp_path, {3: history[1], 1: history[0]}, history[2]) == "3"


@pytest.mark.feature("gate-readers-know-reservation")
def test_a_gate_passes_over_the_record_of_a_commit_outside_its_history(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, history: list[str]
) -> None:
    assert _gate_plan(monkeypatch, tmp_path, {3: history[2], 2: "f" * 40, 1: history[0]}, history[1]) == "1"


@pytest.mark.feature("gate-readers-know-reservation")
@pytest.mark.parametrize(("event", "searched"), [("workflow_dispatch", 1), ("pull_request", 0), ("merge_group", 0)])
def test_only_a_gate_plans_past_the_creation_of_its_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], event: str, searched: int
) -> None:
    head = subprocess.run(["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True).stdout.strip()

    def gh_api(args: list[str], timeout: int) -> subprocess.CompletedProcess[bytes]:
        found = {"artifacts": []} if "/artifacts" in args[0] else {"workflow_runs": [_run(1, head_sha=head)]}
        return subprocess.CompletedProcess(args, 0, json.dumps(found).encode())

    monkeypatch.setattr(ci_test_plan.rate_limit, "gh_api", gh_api)
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    flags = ["--repository", REPOSITORY, "--head", head, "--before", "2026-10-16T00:00:00Z"]
    monkeypatch.setattr(sys, "argv", ["ci_test_plan", *flags, "--out", str(tmp_path / "p.json")])
    try:
        with pytest.raises(SystemExit) as ended:
            runpy.run_path(str(ci_test_plan.__file__), run_name="__main__")
    finally:
        gc.enable()
    assert ended.value.code == 0
    assert f"Searched {searched} dev push runs" in capsys.readouterr().out


def _packed_zip(manifest):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(ci_test_plan.PACKED_FILE, json.dumps(dep_manifest.pack(manifest)))
    return buffer.getvalue()


def test_a_run_that_kept_the_packed_manifest_is_read_from_it(monkeypatch: pytest.MonkeyPatch) -> None:
    full = {**_manifest(1), "lines": {"tests/test_a.py::test_a": {"hooks/a.py": [1, 2]}}}
    downloads: list[str] = []

    def api(endpoint: str) -> bytes:
        if "/artifacts?" in endpoint:
            names = ["dep-manifest", ci_test_plan.PACKED, *sorted(ci_test_plan.COVERAGE)]
            listed = [{"id": number, "name": name, "expired": False} for number, name in enumerate(names)]
            return json.dumps({"artifacts": listed}).encode()
        if endpoint.endswith("/zip"):
            downloads.append(endpoint)
            return _packed_zip(full) if endpoint.endswith("/artifacts/1/zip") else _zip({})
        return json.dumps({"workflow_runs": [_run(1)]}).encode()

    def jobs(endpoint, size=None):
        return [{"name": name, "conclusion": "success"} for name in sorted(ci_test_plan.UNIT_JOBS)]

    monkeypatch.setattr(ci_test_plan, "_api", api)
    monkeypatch.setattr(ci_test_plan, "read_jobs", jobs)
    run, manifest = ci_test_plan.find_record(REPOSITORY, LATER)
    assert run["id"] == 1
    assert downloads == [f"{ACTIONS}/artifacts/1/zip"]
    assert manifest == full


@pytest.mark.parametrize(
    "packed",
    [
        {"files": [], "spans": [], "tests": {"t": [[0], 3, False]}},
        {"files": [[]], "tests": {}},
        {"files": [[]], "spans": [], "tests": {"t": 1}},
        {"files": [[]], "spans": [], "tests": {"t": [[0], 0, False]}, "lines": {"t": [2]}},
    ],
)
def test_a_malformed_packed_manifest_is_unusable(packed):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(ci_test_plan.PACKED_FILE, json.dumps({"commit": "c", "units": ["u"], **packed}))
    with pytest.raises(ci_test_plan.UnusableRecord):
        ci_test_plan._manifest(buffer.getvalue())


def test_a_files_list_shared_by_many_tests_is_checked_once(monkeypatch):
    shared = ["tests/test_a.py"]
    manifest = {
        "commit": "c",
        "units": ["hooks/a.py::a"],
        "tests": {f"t{n}": {"units": [0], "files": shared, "escapes": False} for n in range(3)},
    }
    checked = []
    strings = ci_test_plan._strings

    def counted(value):
        checked.append(value)
        return strings(value)

    monkeypatch.setattr(ci_test_plan, "_strings", counted)
    assert ci_test_plan._valid_manifest(manifest)
    assert checked == [manifest["units"], shared]


@pytest.mark.parametrize(
    ("units", "valid"),
    [([], True), ([0, 1], True), ([1, 0], True), ([0, True], False), ([0, 2], False), ([1, -1], False)],
)
def test_test_units_must_be_integers_inside_the_unit_table(units, valid):
    manifest = {
        "commit": "c",
        "units": ["hooks/a.py::a", "hooks/a.py::b"],
        "tests": {"t": {"units": units, "files": [], "escapes": False}},
    }
    assert ci_test_plan._valid_manifest(manifest) is valid
