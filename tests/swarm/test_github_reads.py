import importlib
import json
import os
import socket
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import github_app, github_app_cli
from scripts.swarm import github_reads, github_sampler, run_wait
from tests.swarm.test_run_wait import ENDPOINT, JOBS, RUN, actions  # noqa: F401

READ = ["gh", "api", ENDPOINT]
TOKEN = "ghp_value_that_never_reaches_disk"


@pytest.mark.parametrize("account", ["missing", "blank"])
@pytest.mark.feature("job-log-without-stored-login")
def test_job_logs_without_account_identity_are_read_without_retaining_a_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, account: str
) -> None:
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GH_CONFIG_DIR", str(tmp_path / "gh"))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))

    def identity(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if account == "missing":
            raise subprocess.CalledProcessError(1, command, stderr="could not find key user")
        return subprocess.CompletedProcess(command, 0, " \n", "")

    monkeypatch.setattr(github_reads.subprocess, "run", identity)
    endpoint = "repos/o/r/actions/jobs/1/logs"
    logs = iter(["first account log", "second account log"])
    assert github_reads.job_log(endpoint, lambda: next(logs)) == "first account log"
    assert github_reads.job_log(endpoint, lambda: next(logs)) == "second account log"
    assert not list((tmp_path / "state").rglob("*.log"))


@pytest.fixture
def clock(monkeypatch):
    for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    now = [1_000.0]
    monkeypatch.setattr(run_wait, "_now", lambda: now[0])
    monkeypatch.setattr(time, "time", lambda: now[0])
    return now


def test_waits_on_one_running_run_share_one_read_until_it_ages(actions, clock):  # noqa: F811
    assert run_wait.run_resolution(RUN) == ""
    importlib.reload(github_reads)
    clock[0] += github_reads.RUN_TTL_S - 1
    assert run_wait.run_resolution(RUN) == ""
    assert run_wait._run("org/repo", "123", "reader") == {"status": "in_progress", "conclusion": None}
    assert actions["asked"] == [READ]
    clock[0] += 1
    actions["run"] = {"status": "completed", "conclusion": "success"}
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, now green"
    assert actions["asked"] == [READ, READ]


def test_a_finished_run_is_read_fresh_for_every_decision(actions, clock):  # noqa: F811
    actions["run"] = {"status": "completed", "conclusion": "success"}
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, now green"
    actions["run"] = {"status": "completed", "conclusion": "failure"}
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, now red; the run concluded failure"
    assert actions["asked"] == [READ, READ, ["gh", "api", JOBS]]


def test_a_cached_run_is_served_only_to_the_credential_that_read_it(actions, clock, monkeypatch):  # noqa: F811
    assert run_wait.run_resolution(RUN) == ""
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    assert run_wait.run_resolution(RUN) == ""
    assert run_wait.run_resolution(RUN) == ""
    monkeypatch.setenv("GH_TOKEN", "another token")
    assert run_wait.run_resolution(RUN) == ""
    monkeypatch.delenv("GH_TOKEN")
    monkeypatch.setenv("GITHUB_TOKEN", TOKEN)
    assert run_wait.run_resolution(RUN) == ""
    monkeypatch.delenv("GITHUB_TOKEN")
    monkeypatch.setenv("GH_CONFIG_DIR", "/elsewhere")
    assert run_wait.run_resolution(RUN) == ""
    assert actions["asked"] == [READ] * 4
    assert not any(TOKEN in path.name or TOKEN in path.read_text() for path in github_reads.home().iterdir())


@pytest.mark.parametrize(
    "environ, label",
    [
        ({}, "gh config default"),
        ({"GH_CONFIG_DIR": "/elsewhere"}, "gh config /elsewhere"),
        ({"GITHUB_TOKEN": TOKEN}, "GITHUB_TOKEN"),
        ({"GH_TOKEN": TOKEN, "GITHUB_TOKEN": TOKEN}, "GH_TOKEN"),
        ({"GH_TOKEN": "", "GITHUB_TOKEN": TOKEN}, "GITHUB_TOKEN"),
    ],
)
def test_the_credential_source_is_named_by_variable(clock, monkeypatch, environ, label):
    for name, value in environ.items():
        monkeypatch.setenv(name, value)
    assert github_reads.source() == label


def test_the_cache_lives_in_the_agentihooks_home(actions, clock, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    assert github_reads.home() == tmp_path / "github-reads"
    assert run_wait.run_resolution(RUN) == ""
    assert sorted(path.suffix for path in github_reads.home().iterdir()) == [".json", ".jsonl"]


def test_a_missing_agentihooks_home_is_created_for_the_cache_and_the_counts(actions, clock, monkeypatch, tmp_path):  # noqa: F811
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "missing" / "home"))
    assert run_wait.run_resolution(RUN) == ""
    assert run_wait.run_resolution(RUN) == ""
    assert actions["asked"] == [READ]
    assert github_reads.counts(0, 2_000) == {"waits.checks": 1}


def test_a_reader_that_charges_nothing_still_creates_the_missing_home(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "missing" / "home"))
    running = {"status": "in_progress"}
    assert github_reads.run("repos/org/repo/actions/runs/1", 1_000.0, lambda: running) == running
    assert github_reads.run("repos/org/repo/actions/runs/1", 1_001.0, pytest.fail) == running


def test_each_run_has_its_own_entry(actions, clock):  # noqa: F811
    other = RUN.replace("/123", "/456")
    assert run_wait.run_resolution(RUN) == ""
    assert run_wait.run_resolution(other) == ""
    assert actions["asked"] == [READ, ["gh", "api", ENDPOINT.replace("/123", "/456")]]


def test_a_corrupt_entry_is_read_again(actions, clock):  # noqa: F811
    assert run_wait.run_resolution(RUN) == ""
    for body in ("not json", "[]", "{}"):
        (entry,) = github_reads.home().glob("*.json")
        entry.write_text(body)
        assert run_wait.run_resolution(RUN) == ""
    assert actions["asked"] == [READ] * 4


def test_an_unwritable_home_still_reads_every_run(actions, clock, monkeypatch, tmp_path):  # noqa: F811
    blocked = tmp_path / "blocked"
    blocked.write_text("")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(blocked))
    assert run_wait.run_resolution(RUN) == ""
    actions["run"] = {"status": "completed", "conclusion": "success"}
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, now green"
    assert actions["asked"] == [READ, READ]
    assert github_reads.counts(0, 2_000) == {}


def test_a_read_counts_against_the_caller_it_names(actions, clock):  # noqa: F811
    run_wait._api(ENDPOINT, "merge_queue")
    assert github_reads.counts(0, 2_000) == {"merge_queue": 1}


def test_an_unread_run_is_not_cached(actions, clock):  # noqa: F811
    actions["code"], actions["stderr"] = 1, b"HTTP 502: Bad Gateway"
    assert run_wait.run_resolution(RUN) == ""
    actions["code"] = 0
    assert run_wait.run_resolution(RUN) == ""
    assert actions["asked"] == [READ, READ]


def test_each_charged_request_counts_against_its_caller_without_token_values(actions, clock, monkeypatch):  # noqa: F811
    monkeypatch.setenv("GH_TOKEN", TOKEN)
    assert run_wait.run_resolution(RUN) == ""
    assert run_wait._run("org/repo", "123", "reader") == {"status": "in_progress", "conclusion": None}
    clock[0] += github_reads.RUN_TTL_S
    assert run_wait._run("org/repo", "123", "reader") == {"status": "in_progress", "conclusion": None}
    clock[0] += github_reads.RUN_TTL_S
    actions["run"] = {"status": "completed", "conclusion": "failure"}
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, now red; the run concluded failure"
    assert github_reads.counts(0, clock[0] + 1) == {"waits.checks": 3, "reader": 1}
    assert github_reads.counts(1_000.0 + github_reads.RUN_TTL_S, clock[0]) == {"reader": 1}
    log = github_reads.home() / "charged.jsonl"
    assert TOKEN not in log.read_text()
    rows = [json.loads(line) for line in log.read_text().splitlines()]
    assert rows[0] == {
        "at": 1_000.0,
        "caller": "waits.checks",
        "host": socket.gethostname(),
        "source": "GH_TOKEN",
        "endpoint": ENDPOINT,
    }
    assert [row["endpoint"] for row in rows] == [ENDPOINT, ENDPOINT, ENDPOINT, JOBS]


def test_counts_skip_unreadable_lines(actions, clock):  # noqa: F811
    github_reads.home().mkdir(parents=True, exist_ok=True)
    with (github_reads.home() / "charged.jsonl").open("a") as log:
        log.write('not json\n[]\n{}\n{"at": 1000.0}\n')
    assert run_wait.run_resolution(RUN) == ""
    assert github_reads.counts(0, 2_000) == {"waits.checks": 1}


def test_counts_are_empty_before_any_charged_request():
    assert github_reads.counts(0, 2_000) == {}


def test_nested_cache_home_retains_runs_snapshots_and_caller_counts(monkeypatch, tmp_path):
    for reader in ("run", "snapshot", "charge"):
        monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / reader / "nested" / "state"))
        if reader == "charge":
            github_reads.charge("doctor.ci", "jobs", 1_000)
            assert github_reads.counts(0, 1_001) == {"doctor.ci": 1}
        else:
            calls = []
            payload = {"status": "in_progress", "head": "first"}

            def fetch():
                calls.append(1)
                return payload

            read = getattr(github_reads, reader)
            assert read("first", 1_000, fetch) == payload
            assert read("first", 1_001, fetch) == payload
            assert len(calls) == 1


def test_snapshots_keep_distinct_resources_and_retry_partial_results(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    responses = iter([{"pull": "first"}, {"pull": "second"}, {"pull": None}, {"pull": "recovered"}])

    def fetch():
        return next(responses)

    assert github_reads.snapshot("first", 1_000, fetch) == {"pull": "first"}
    assert github_reads.snapshot("second", 1_000, fetch) == {"pull": "second"}
    assert github_reads.snapshot("first", 1_001, fetch) == {"pull": "first"}
    assert github_reads.snapshot("partial", 1_000, fetch) == {"pull": None}
    assert github_reads.snapshot("partial", 1_001, fetch) == {"pull": "recovered"}


@pytest.mark.feature("tick-view-pull-batch-cache-ttl")
def test_snapshot_serves_a_caller_given_ttl_past_the_default_run_ttl(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    calls = []

    def fetch():
        calls.append(1)
        return {"pull": "steady"}

    assert github_reads.snapshot("ttl-case", 1_000, fetch, ttl=180) == {"pull": "steady"}
    assert github_reads.snapshot("ttl-case", 1_000 + github_reads.RUN_TTL_S + 1, fetch, ttl=180) == {"pull": "steady"}
    assert len(calls) == 1
    assert github_reads.snapshot("ttl-case", 1_000 + 181, fetch, ttl=180) == {"pull": "steady"}
    assert len(calls) == 2


@pytest.mark.parametrize("kind", ["job_log", "snapshot"])
def test_retained_readers_share_the_lock_with_an_existing_process(kind, monkeypatch, tmp_path):
    import fcntl
    import threading
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("GH_TOKEN", "lock-compatibility-test")
    reader = getattr(github_reads, kind)
    payload = "saved" if kind == "job_log" else {"pull": "saved"}

    def read(fetch):
        return reader("resource", fetch) if kind == "job_log" else reader("resource", 1_000, fetch)

    assert read(lambda: payload) == payload
    suffix = "*.log" if kind == "job_log" else "*.json"
    entry = next(github_reads.home().glob(suffix))
    entry.unlink()
    original = fcntl.flock
    contended = []
    attempted = threading.Event()

    def acquire(fd, operation):
        try:
            original(fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            contended.append(True)
            attempted.set()
            original(fd, operation)
        else:
            attempted.set()

    fetches = []
    with entry.with_suffix(".lock").open("a") as holder, ThreadPoolExecutor() as pool:
        original(holder, fcntl.LOCK_EX)
        monkeypatch.setattr(fcntl, "flock", acquire)
        future = pool.submit(read, lambda: fetches.append(1) or payload)
        try:
            assert attempted.wait(5)
            if kind == "job_log":
                entry.write_text(payload)
            else:
                entry.write_text(json.dumps({"at": 1_000, "snapshot": payload}))
        finally:
            original(holder, fcntl.LOCK_UN)
        assert future.result(timeout=5) == payload
    assert contended == [True]
    assert fetches == []


def response(status, body="", **headers):
    fields = "\r\n".join(f"{key}: {value}" for key, value in headers.items())
    return f"HTTP/2.0 {status}\r\n{fields}\r\n\r\n{body}"


def test_conditional_pages_share_reads_then_revalidate_without_charging_unchanged_data(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("GH_TOKEN", "conditional-test-token")
    now = [1_000.0]
    monkeypatch.setattr(github_reads.time, "time", lambda: now[0])
    calls = []
    outputs = iter(
        [
            response(200, '{"jobs": [{"id": 1}]}', ETag='"one"'),
            response(304),
            response(200, '{"jobs": [{"id": 2}]}', ETag='"two"'),
        ]
    )

    import subprocess

    from scripts.ci_queue_retry import _api

    def run(command, **options):
        calls.append(tuple(command[2:]))
        return subprocess.CompletedProcess(command, 0, stdout=next(outputs))

    monkeypatch.setattr(subprocess, "run", run)
    fetch = _api
    endpoint = "repos/o/r/actions/runs/7/jobs?per_page=100"
    assert github_reads.conditional_pages("lost_runner.jobs", endpoint, fetch) == [{"jobs": [{"id": 1}]}]
    now[0] += 59
    assert github_reads.conditional_pages("another", endpoint, fetch) == [{"jobs": [{"id": 1}]}]
    assert len(calls) == 1
    now[0] += 1
    assert github_reads.conditional_pages("lost_runner.jobs", endpoint, fetch) == [{"jobs": [{"id": 1}]}]
    assert calls[-1] == (endpoint, "--include", "-H", 'If-None-Match: "one"')
    assert github_reads.counts(1_000, 1_061) == {"lost_runner.jobs": 1}
    now[0] += 60
    assert github_reads.conditional_pages("lost_runner.jobs", endpoint, fetch) == [{"jobs": [{"id": 2}]}]
    assert github_reads.counts(1_000, 1_121) == {"lost_runner.jobs": 2}


def test_conditional_pages_keep_cached_links_on_304_and_drop_removed_pages(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    now = [1_000.0]
    monkeypatch.setattr(github_reads.time, "time", lambda: now[0])
    first = "repos/o/r/jobs?per_page=1"
    second = "https://api.github.com/repos/o/r/jobs?per_page=1&page=2"
    outputs = iter(
        [
            response(200, '{"jobs": [1]}', ETag='"one"', Link=f'<{second}>; rel="next"'),
            response(200, '{"jobs": [2]}', ETag='"two"'),
            response(304),
            response(304),
            response(200, '{"jobs": [3]}', ETag='"three"'),
        ]
    )
    calls = []

    def fetch(*args):
        calls.append(args)
        return next(outputs)

    assert github_reads.conditional_pages("jobs", first, fetch) == [{"jobs": [1]}, {"jobs": [2]}]
    now[0] += 60
    assert github_reads.conditional_pages("jobs", first, fetch) == [{"jobs": [1]}, {"jobs": [2]}]
    assert calls[3] == (second, "--include", "-H", 'If-None-Match: "two"')
    now[0] += 60
    assert github_reads.conditional_pages("jobs", first, fetch) == [{"jobs": [3]}]
    assert len(calls) == 5


def test_conditional_pages_without_etags_or_with_a_new_credential_read_fresh(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    now = [1_000.0]
    monkeypatch.setattr(github_reads.time, "time", lambda: now[0])
    calls = []

    def fetch(*args):
        calls.append(args)
        return response(200, '{"jobs": []}')

    for token in ("first-test-token", "second-test-token", "first-test-token"):
        monkeypatch.setenv("GH_TOKEN", token)
        assert github_reads.conditional_pages("jobs", "resource", fetch) == [{"jobs": []}]
        now[0] += 60
    assert calls == [("resource", "--include")] * 3


def test_conditional_pages_accept_a_304_gh_error_but_propagate_other_errors(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    now = [1_000.0]
    monkeypatch.setattr(github_reads.time, "time", lambda: now[0])
    outputs = iter(
        [
            response(200, '{"jobs": []}', ETag='"one"'),
            subprocess.CalledProcessError(1, ["gh"], output=response(304)),
            subprocess.CalledProcessError(1, ["gh"], output=response(403, '{"message": "refused"}')),
        ]
    )

    def fetch(*args):
        found = next(outputs)
        if isinstance(found, Exception):
            raise found
        return found

    assert github_reads.conditional_pages("jobs", "resource", fetch) == [{"jobs": []}]
    now[0] += 60
    assert github_reads.conditional_pages("jobs", "resource", fetch) == [{"jobs": []}]
    now[0] += 60
    with pytest.raises(subprocess.CalledProcessError):
        github_reads.conditional_pages("jobs", "resource", fetch)


def test_conditional_pages_reject_a_non_success_response_with_its_diagnostics(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    output = response(403, '{"message": "refused"}')
    with pytest.raises(subprocess.CalledProcessError) as error:
        github_reads.conditional_pages("jobs", "resource", lambda *args: output)
    assert error.value.returncode == 1
    assert error.value.cmd == ["gh", "api", "resource", "--include"]
    assert error.value.stdout == output


def test_conditional_pages_split_headers_from_pretty_json_at_the_first_blank_line(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    body = '{\n\n"jobs": [1]\n}'
    assert github_reads.conditional_pages("jobs", "resource", lambda *args: response(200, body)) == [{"jobs": [1]}]


def test_conditional_pages_without_a_validator_still_share_one_interval(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    calls = []

    def fetch(*args):
        calls.append(args)
        return response(200, '{"jobs": []}')

    assert github_reads.conditional_pages("jobs", "resource", fetch) == [{"jobs": []}]
    assert github_reads.conditional_pages("jobs", "resource", fetch) == [{"jobs": []}]
    assert calls == [("resource", "--include")]


def test_conditional_pages_use_distinct_cache_entries_for_every_page(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    keys = []
    outputs = iter(
        [
            response(200, '{"jobs": [1]}', Link='<second>; rel="next"'),
            response(200, '{"jobs": [2]}'),
        ]
    )

    def snapshot(key, now, fetch):
        assert key is not None
        assert key not in keys
        keys.append(key)
        return fetch()

    monkeypatch.setattr(github_reads, "snapshot", snapshot)
    assert github_reads.conditional_pages("jobs", "first", lambda *args: next(outputs)) == [
        {"jobs": [1]},
        {"jobs": [2]},
    ]
    assert len(keys) == 2


def test_conditional_pages_revalidate_an_etag_that_contains_a_colon(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    now = [1_000.0]
    monkeypatch.setattr(github_reads.time, "time", lambda: now[0])
    calls = []
    outputs = iter([response(200, '{"jobs": [1]}', ETag='"v:1"'), response(304)])

    def fetch(*args):
        calls.append(args)
        return next(outputs)

    assert github_reads.conditional_pages("jobs", "resource", fetch) == [{"jobs": [1]}]
    now[0] += github_reads.RUN_TTL_S
    assert github_reads.conditional_pages("jobs", "resource", fetch) == [{"jobs": [1]}]
    assert calls[1] == ("resource", "--include", "-H", 'If-None-Match: "v:1"')


def test_conditional_pages_stop_at_a_next_link_already_read(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    outputs = iter(
        [
            response(200, '{"jobs": [1]}', Link='<second>; rel="next"'),
            response(200, '{"jobs": [2]}', Link='<first>; rel="next"'),
        ]
    )
    assert github_reads.conditional_pages("jobs", "first", lambda *args: next(outputs)) == [
        {"jobs": [1]},
        {"jobs": [2]},
    ]


@pytest.mark.parametrize(
    "output",
    [
        b"HTTP/2.0 304 Not Modified\r\nETag: one\r\n\r\n",
        "HTTP/2.0 304 Not Modified\nETag: one\n\n",
    ],
)
def test_not_modified_subprocess_errors_preserve_output_and_spend_no_primary_quota(monkeypatch, tmp_path, output):
    import subprocess

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    failure = subprocess.CalledProcessError(1, ["gh"], output=output)

    def run(*args, **kwargs):
        raise failure

    with pytest.raises(subprocess.CalledProcessError) as error:
        github_reads.rest("jobs", ["api", "resource", "--include"], run)
    assert error.value is failure
    assert github_reads.counts(0, float("inf")) == {}


@pytest.mark.parametrize(
    "output, expected",
    [
        (None, False),
        ("", False),
        (b"", False),
        (b"HTTP/1.1 304 Not Modified\r\n\xff", True),
        (b"HTTP/2.0 3040 Wrong\r\n\xff", False),
        ("HTTP/2.0 200 OK\n", False),
        ("prefix HTTP/2.0 304 Not Modified\n", False),
    ],
)
def test_not_modified_recognizes_only_an_initial_304_status(output, expected):
    assert github_reads._not_modified(output) is expected


def test_rest_accounts_for_leading_slash_endpoints_and_retains_the_query(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    endpoint = "/repos/o/r/jobs?per_page=100"
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="{}")

    github_reads.rest("jobs", ["api", "-X", "GET", endpoint], run)
    assert calls == [["gh", "api", "-X", "GET", endpoint]]
    rows = [json.loads(line) for line in (github_reads.home() / "charged.jsonl").read_text().splitlines()]
    assert [(row["caller"], row["endpoint"]) for row in rows] == [("jobs", endpoint)]


def test_rest_strips_slurped_page_headers_into_one_json_array(monkeypatch, tmp_path):
    import subprocess

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    out = '[HTTP/2.0 200 OK\nEtag: "a"\r\n\r\n{"jobs": [1]}\n,HTTP/2.0 200 OK\nEtag: "b"\r\n\r\n{"jobs": [2]}]'

    def run(command, **kwargs):
        return subprocess.CompletedProcess(command, 0, stdout=out)

    result = github_reads.rest("jobs", ["api", "repos/o/r/actions/runs/1/jobs", "--paginate", "--slurp"], run)
    assert json.loads(result.stdout) == [{"jobs": [1]}, {"jobs": [2]}]


def test_location_runs_a_checkout_path_in_place_and_a_repository_name_through_gh_repo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_LOCATION_PROBE", "kept")
    assert github_reads.location("/home/someone/agentihooks") == {"cwd": "/home/someone/agentihooks"}
    named = github_reads.location("o/r")
    assert named == {"env": {**os.environ, "GH_REPO": "o/r"}}
    assert named["env"]["AGENTIHOOKS_LOCATION_PROBE"] == "kept"


APP_KEY = {
    "HIVE_GITHUB_AUTH_MODE": "app",
    "GITHUB_APP_PRIVATE_KEY": "pem",
    "GITHUB_APP_ID": "1",
    "GITHUB_APP_INSTALLATION_ID": "2",
}


def _recorder(calls: list[tuple[list[str], dict[str, Any]]]) -> Callable[..., subprocess.CompletedProcess[str]]:
    """A gh runner that records each command and its options and answers an empty JSON object."""

    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0, stdout="{}")

    return run


@pytest.fixture
def app_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> tuple[Mock, Mock]:
    """A process holding the App key, on a host with the system client, whose token mint and rate limit read are
    answered offline."""
    client = tmp_path / "system" / "gh"
    client.parent.mkdir()
    client.touch()
    client.chmod(0o755)
    monkeypatch.setattr(github_app_cli, "CLIENT", str(client))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    for name, value in APP_KEY.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(github_app_cli, "_AUTH", None)
    monkeypatch.setattr(github_app.jwt, "encode", Mock(return_value="signed"))
    minted = Mock(status_code=201)
    minted.json.return_value = {
        "token": "minted",
        "expires_at": "2999-01-01T00:00:00+00:00",
        "permissions": {},
        "repositories": [],
    }
    post = Mock(return_value=minted)
    monkeypatch.setattr(github_app.requests, "post", post)
    reply = Mock(headers={"X-RateLimit-Remaining": "5000", "X-RateLimit-Limit": "5000", "X-RateLimit-Reset": "1"})
    get = Mock(return_value=reply)
    monkeypatch.setattr(github_app_cli.requests, "get", get)
    return post, get


@pytest.mark.feature("controller-gh-token-in-process")
def test_a_process_holding_the_app_key_runs_gh_on_its_own_cached_app_token(app_key: tuple[Mock, Mock]) -> None:
    post, get = app_key
    calls: list[tuple[list[str], dict[str, Any]]] = []
    run = _recorder(calls)
    github_reads.rest("tick", ["api", "repos/o/r/pulls/1"], run, env={**os.environ, "GH_REPO": "o/r"}, text=True)
    github_reads.rest("tick", ["api", "rate_limit"], run)
    assert [command for command, _ in calls] == [
        [github_app_cli.CLIENT, "api", "repos/o/r/pulls/1"],
        [github_app_cli.CLIENT, "api", "rate_limit"],
    ]
    first, second = (options for _, options in calls)
    assert first["env"]["GH_TOKEN"] == second["env"]["GH_TOKEN"] == "minted"
    assert first["env"]["GH_REPO"] == "o/r"
    assert first["env"]["GH_TELEMETRY"] == second["env"]["GH_TELEMETRY"] == "disabled"
    assert "GH_REPO" not in second["env"]
    assert first["text"] is True
    assert post.call_count == 1
    assert get.call_count == 1


@pytest.mark.feature("controller-gh-token-in-process")
@pytest.mark.parametrize("state", ["missing", "directory", "not-executable"])
def test_a_host_without_the_system_client_leaves_gh_to_its_wrapper(
    app_key: tuple[Mock, Mock], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    post, _ = app_key
    monkeypatch.setenv("PATH", str(Path(github_app_cli.CLIENT).parent))
    client = tmp_path / "absent" / "gh"
    client.parent.mkdir()
    if state == "directory":
        client.mkdir()
    elif state == "not-executable":
        client.touch()
        client.chmod(0o644)
    monkeypatch.setattr(github_app_cli, "CLIENT", str(client))
    calls: list[tuple[list[str], dict[str, Any]]] = []
    github_reads.rest("tick", ["api", "repos/o/r/pulls/1"], _recorder(calls), text=True)
    command, options = calls[0]
    assert command == ["gh", "api", "repos/o/r/pulls/1"]
    assert options.pop("env")["AGENTIHOOKS_GITHUB_READER"] == "tick"
    assert options == {"text": True}
    post.assert_not_called()


@pytest.mark.feature("controller-gh-token-in-process")
@pytest.mark.parametrize(
    "mode, key",
    [("app", None), ("token", "pem"), (None, "pem")],
    ids=["app-mode-without-the-key", "token-mode-with-the-key", "no-mode-with-the-key"],
)
def test_a_process_that_cannot_mint_the_app_token_leaves_gh_to_its_wrapper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str | None, key: str | None
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    for name, value in (("HIVE_GITHUB_AUTH_MODE", mode), ("GITHUB_APP_PRIVATE_KEY", key)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setattr(github_app_cli, "signed", Mock(side_effect=AssertionError("signed without the App key")))
    calls: list[tuple[list[str], dict[str, Any]]] = []
    github_reads.rest("tick", ["api", "repos/o/r/pulls/1"], _recorder(calls), text=True)
    github_reads.rest("tick", ["api", "rate_limit"], _recorder(calls))
    if mode == "app":
        for _, options in calls:
            assert options.pop("env")["AGENTIHOOKS_GITHUB_READER"] == "tick"
    assert calls == [(["gh", "api", "repos/o/r/pulls/1"], {"text": True}), (["gh", "api", "rate_limit"], {})]


@pytest.mark.feature("controller-gh-token-in-process")
def test_a_call_the_process_cannot_sign_runs_through_the_wrapper_unchanged(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    for name, value in APP_KEY.items():
        monkeypatch.setenv(name, value)
    signed = Mock(return_value=None)
    monkeypatch.setattr(github_app_cli, "signed", signed)
    calls: list[tuple[list[str], dict[str, Any]]] = []
    github_reads.rest("tick", ["api", "repos/o/r/pulls/1"], _recorder(calls), text=True)
    github_reads.rest("tick", ["api", "rate_limit"], _recorder(calls))
    github_reads.rest("tick", ["api", "rate_limit"], _recorder(calls), env={})
    for _, options in calls:
        assert options.pop("env")["AGENTIHOOKS_GITHUB_READER"] == "tick"
    assert calls == [
        (["gh", "api", "repos/o/r/pulls/1"], {"text": True}),
        (["gh", "api", "rate_limit"], {}),
        (["gh", "api", "rate_limit"], {}),
    ]
    for call in signed.call_args_list:
        assert call.args[1]["AGENTIHOOKS_GITHUB_READER"] == "tick"
        assert call.args[1]["GH_TELEMETRY"] == "disabled"
    assert signed.call_args_list[-1].args[1] == {"AGENTIHOOKS_GITHUB_READER": "tick", "GH_TELEMETRY": "disabled"}


@pytest.mark.feature("run-wait-ends-on-suite-event")
def test_forgetting_a_running_run_makes_the_next_read_fresh(actions, clock) -> None:  # noqa: F811
    assert run_wait.run_resolution(RUN) == ""
    actions["run"] = {"status": "completed", "conclusion": "success"}
    assert run_wait.run_resolution(RUN) == ""
    run_wait.forget(RUN)
    assert run_wait.run_resolution(RUN) == f"checks on {RUN}, now green"
    run_wait.forget(RUN)
    assert actions["asked"] == [READ, READ]


@pytest.mark.feature("github-requests-per-machine")
def test_the_sampler_counts_requests_per_machine_and_reader(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(socket, "gethostname", lambda: "hive-a")
    github_reads.charge("agent.one", "repos/o/r/actions/runs/1", 10.0)
    github_reads.charge("agent.one", "repos/o/r/actions/runs/2", 11.0)
    github_reads.charge("agent.two", "graphql", 11.0)
    github_reads.charge("agent.two", "repos/o/r/actions/runs/1", 20.0)
    monkeypatch.setattr(socket, "gethostname", lambda: "hive-b")
    github_reads.charge("agent.one", "repos/o/r/actions/runs/1", 12.0)
    old = {"at": 12.0, "caller": "agent.one", "source": github_reads.source(), "endpoint": "repos/o/r"}
    with (github_reads.home() / "charged.jsonl").open("a") as log:
        log.write(f"not json\n{json.dumps(old)}\n")
    counted = {"hive-a": {"agent.one": 2}, "hive-b": {"agent.one": 1}, "unnamed": {"agent.one": 1}}
    assert github_sampler.machine_counts(10.0, 20.0) == counted
    clock = iter((10.0, 20.0))
    port: Any = SimpleNamespace(rate_limit=lambda deadline: SimpleNamespace(used=5, reset=100))
    sampled = github_sampler.sample(0, provider=port, clock=lambda: next(clock))
    assert sampled["machines"] == counted
    assert sampled["callers"] == {"agent.one": 4}
