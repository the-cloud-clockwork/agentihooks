import json
import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.ci_budget import defects
from scripts.swarm import metrics_outbox
from scripts.swarm.health import standing
from scripts.swarm.store import PREFIX
from scripts.swarm_ledger import ledger_comments

CI_SPEED_READ = True
NOW_MS = 1_791_540_000_000
URL = "https://github.com/o/r/actions/runs/{}/job/9"
TEXT = (
    "A pull request Tests run took 16 minutes 8 seconds from push to Gate Required, over the 15 minute budget."
    " Its slowest stage mutation-shard took 14 minutes 4 seconds against 3 minutes 30 seconds."
)


def _run(run_id, started, updated, conclusion="success", branch="eng-1"):
    return {
        "id": run_id,
        "event": "pull_request",
        "status": "completed",
        "conclusion": conclusion,
        "head_branch": branch,
        "run_started_at": f"2026-10-09T07:{started}Z",
        "updated_at": f"2026-10-09T07:{updated}Z",
    }


def _job(name, created, completed, run_id=1):
    return {
        "name": name,
        "created_at": f"2026-10-09T07:{created}Z",
        "completed_at": f"2026-10-09T07:{completed}Z",
        "conclusion": "success",
        "html_url": URL.format(run_id),
    }


def _jobs(run_id, gate_end):
    return [
        _job("mutation-shard", "00:05", "14:09", run_id),
        _job("split", "00:05", "00:20", run_id),
        _job("Gate — Required", "14:10", gate_end, run_id),
    ]


RUNS = [
    _run(1, "00:00", "16:08"),
    _run(2, "00:00", "06:00"),
    _run(3, "00:00", "15:30"),
    _run(4, "00:00", "20:00", "cancelled"),
    _run(5, "00:00", "20:00", branch="dev"),
]
JOBS = {1: _jobs(1, "16:08"), 3: _jobs(3, "14:50")}


@pytest.fixture
def swarm():
    from tests.store_double import StoreDouble

    store = SimpleNamespace(redis=StoreDouble())
    return store, SimpleNamespace(repo="/repo")


def _found(store):
    return standing.read(store.redis, "sw").get("ci_overrun")


LISTED = {"answer": lambda event: [], "broken": {}}


@pytest.fixture(autouse=True)
def listing(monkeypatch):
    reads = []

    def read_runs(repo_dir, since_s, event="pull_request"):
        reads.append((repo_dir, since_s, event))
        if event in LISTED["broken"]:
            raise LISTED["broken"][event]
        return LISTED["answer"](event)

    monkeypatch.setattr(defects.ci_speed, "read_runs", read_runs)
    monkeypatch.setitem(LISTED, "broken", {})
    monkeypatch.setitem(LISTED, "answer", LISTED["answer"])
    return reads


def _gh(calls, runs=RUNS):
    LISTED["answer"] = lambda event: [r for r in runs if r.get("conclusion") in ("success", "failure")]

    def run(command, **kwargs):
        calls.append((command, kwargs))
        run_id = int(command[2].split("/runs/")[1].split("/")[0])
        return subprocess.CompletedProcess(command, 0, "".join(json.dumps(j) + "\n" for j in JOBS[run_id]), "")

    return run


def _job_reads(calls):
    return [command[2] for command, _ in calls if "/jobs" in command[2]]


def test_keys_sit_under_the_swarm_prefix():
    assert defects.key("sw") == f"{PREFIX}:sw:ci-budget"
    assert defects.key("sw", "seen", "1") == f"{PREFIX}:sw:ci-budget:seen:1"


def test_a_run_over_fifteen_minutes_updates_one_standing_ci_overrun_finding_in_plain_words(swarm):
    store, config = swarm
    calls = []
    actions = defects.refresh("sw", config, store, NOW_MS, run=_gh(calls))
    assert _found(store) == {
        "stage": "ci_overrun",
        "value": 16.1,
        "threshold": 15.0,
        "unit": "minutes from push to Gate Required",
        "detail": TEXT,
        "evidence": ["mutation-shard: 1 run over budget; worst 14 minutes 4 seconds."],
        "links": [{"label": "Slow run 1", "url": URL.format(1)}],
        "fired": 1,
        "episodes": ["1"],
        "first_at": NOW_MS,
        "updated_at": NOW_MS,
    }
    assert ledger_comments.problems(TEXT, "item") == []
    assert actions == ["updated the standing ci overrun finding for a pull request Tests run over fifteen minutes"]
    assert 0 < store.redis.ttl(defects.key("sw", "seen", "1")) <= defects.SEEN_TTL_S
    assert store.redis.exists(defects.key("sw", "seen", "3"))
    assert _job_reads(calls) == [
        "repos/{owner}/{repo}/actions/runs/1/jobs?per_page=100",
        "repos/{owner}/{repo}/actions/runs/3/jobs?per_page=100",
    ]

    later = NOW_MS + defects.REFRESH_MS
    assert defects.refresh("sw", config, store, later, run=_gh(calls)) == []
    assert (_found(store)["fired"], _found(store)["updated_at"]) == (1, NOW_MS)
    assert len(_job_reads(calls)) == 2


def test_each_new_slow_run_updates_the_same_finding_and_counts_once(swarm):
    store, config = swarm
    defects.refresh("sw", config, store, NOW_MS, run=_gh([]))
    JOBS[6] = _jobs(6, "17:30")
    try:
        later = NOW_MS + defects.REFRESH_MS
        defects.refresh("sw", config, store, later, run=_gh([], [*RUNS, _run(6, "00:00", "17:30")]))
    finally:
        del JOBS[6]
    found = _found(store)
    assert (found["fired"], found["episodes"], found["value"], found["updated_at"]) == (2, ["1", "6"], 17.5, later)
    assert found["links"][-1] == {"label": "Slow run 6", "url": URL.format(6)}
    assert len(standing.findings(store.redis, "sw", later)) == 1


def test_standing_finding_groups_each_slow_stage_with_count_worst_time_and_run_links(swarm, monkeypatch):
    store, config = swarm
    monkeypatch.setitem(
        JOBS,
        6,
        [
            _job("mutation-shard (1)", "01:00", "15:00", 6),
            _job("lint", "00:00", "05:00", 6),
            _job("Gate — Required", "17:30", "17:30", 6),
        ],
    )
    monkeypatch.setitem(
        JOBS,
        7,
        [
            _job("mutation-shard (1)", "01:00", "16:00", 7),
            _job("Gate — Required", "18:00", "18:00", 7),
        ],
    )
    runs = [_run(6, "00:00", "17:30"), _run(7, "00:00", "18:00")]
    defects.refresh("sw", config, store, NOW_MS, run=_gh([], runs))
    found = standing.findings(store.redis, "sw", NOW_MS)
    assert len(found) == 1
    assert "mutation-shard: 2 runs over budget; worst 15 minutes." in found[0].evidence
    assert "lint: 1 run over budget; worst 5 minutes." in found[0].evidence
    assert found[0].as_dict()["links"] == [
        {"label": "Slow run 6", "url": URL.format(6)},
        {"label": "Slow run 7", "url": URL.format(7)},
    ]
    assert all("https://" not in text for text in found[0].evidence)
    defects.refresh("sw", config, store, NOW_MS + defects.REFRESH_MS, run=_gh([], runs))
    assert standing.findings(store.redis, "sw", NOW_MS + defects.REFRESH_MS)[0].as_dict() == found[0].as_dict()
    assert standing.read(store.redis, "doctor") == {}


def test_slow_run_samples_older_than_the_window_leave_the_cache_and_the_links(swarm):
    store, config = swarm
    cache = defects.key("sw", "stages")
    old = {"at": NOW_MS - defects.WINDOW_S * 1000, "stages": {"lint": 400}, "url": URL.format(0)}
    store.redis.hset(cache, "0", json.dumps(old))
    defects.refresh("sw", config, store, NOW_MS, run=_gh([]))
    assert store.redis.hget(cache, "0") is None
    assert _found(store)["links"] == [{"label": "Slow run 1", "url": URL.format(1)}]


def test_a_slow_run_sample_keeps_only_stages_strictly_over_a_budget_and_the_run_link(swarm, monkeypatch):
    store, config = swarm
    monkeypatch.setitem(
        JOBS,
        8,
        [
            _job("mutation-shard (1)", "01:00", "04:30", 8),
            _job("unbudgeted", "00:00", "16:40", 8),
            _job("lint", "00:00", "05:00", 8),
            _job("Gate — Required", "17:00", "17:00", 8),
        ],
    )
    run_url = "https://github.com/o/r/actions/runs/8"
    defects.refresh("sw", config, store, NOW_MS, run=_gh([], [{**_run(8, "00:00", "17:00"), "html_url": run_url}]))
    sample = json.loads(store.redis.hget(defects.key("sw", "stages"), "8"))
    gate_ms = round(datetime(2026, 10, 9, 7, 17, tzinfo=UTC).timestamp() * 1000)
    assert sample == {"at": gate_ms, "stages": {"lint": 300}, "url": run_url}
    assert _found(store)["links"] == [{"label": "Slow run 8", "url": run_url}]


@pytest.mark.feature("ci-readers-collected-stage-budget")
@pytest.mark.parametrize(
    ("conclusion", "expected"),
    [
        ("success", "5 minutes 30 seconds"),
        ("failure", "5 minutes 30 seconds"),
        ("skipped", "1 minutes"),
        (None, "1 minutes"),
    ],
)
def test_overrun_description_resolves_the_collected_budget_and_stored_fallback(
    conclusion: str | None, expected: str
) -> None:
    job = {
        **_job("mutation-plan", "00:00", "03:00"),
        "steps": []
        if conclusion is None
        else [{"name": "Take the local actions from the workflow revision for the stats", "conclusion": conclusion}],
    }
    jobs = [job, _job("Gate — Required", "16:00", "17:00")]
    text = defects.defect(_run(8, "00:00", "17:00"), jobs)
    assert text == (
        "A pull request Tests run took 17 minutes from push to Gate Required, over the 15 minute budget."
        f" Its slowest stage mutation-plan took 3 minutes against {expected}."
    )


@pytest.mark.feature("ci-readers-collected-stage-budget")
@pytest.mark.parametrize(
    ("conclusion", "completed", "expected"),
    [
        ("success", "03:00", {}),
        ("failure", "03:00", {}),
        ("success", "05:30", {}),
        ("success", "05:31", {"mutation-plan": 331}),
        ("skipped", "01:00", {}),
        ("skipped", "01:01", {"mutation-plan": 61}),
        ("skipped", "03:00", {"mutation-plan": 180}),
        (None, "03:00", {"mutation-plan": 180}),
    ],
)
def test_overrun_evidence_resolves_the_collected_budget_and_stored_fallback(
    swarm: tuple[SimpleNamespace, SimpleNamespace], conclusion: str | None, completed: str, expected: dict[str, int]
) -> None:
    store, _ = swarm
    job = {
        **_job("mutation-plan", "00:00", completed, 8),
        "steps": []
        if conclusion is None
        else [{"name": "Take the local actions from the workflow revision for the stats", "conclusion": conclusion}],
    }
    jobs = [job, _job("unbudgeted", "00:00", "16:00", 8), _job("Gate — Required", "16:00", "17:00", 8)]
    evidence, links = defects._stage_evidence(store.redis, "sw", _run(8, "00:00", "17:00"), jobs, NOW_MS)
    sample = json.loads(store.redis.hget(defects.key("sw", "stages"), "8"))
    assert sample["stages"] == expected
    assert evidence == tuple(
        f"mutation-plan: 1 run over budget; worst {defects._spoken(spent)}." for spent in expected.values()
    )
    assert links == ({"label": "Slow run 8", "url": URL.format(8)},)


def test_github_is_read_from_the_repository_over_the_window(swarm, listing):
    store, config = swarm
    calls = []
    defects.refresh("sw", config, store, NOW_MS, run=_gh(calls))
    assert listing == [("/repo", NOW_MS / 1000 - defects.WINDOW_S, "pull_request")]
    command, kwargs = next((command, kwargs) for command, kwargs in calls if "/jobs" in command[2])
    assert command == [
        "gh",
        "api",
        "repos/{owner}/{repo}/actions/runs/1/jobs?per_page=100",
        "--paginate",
        "--jq",
        ".jobs[] | {id, name, created_at, started_at, completed_at, conclusion, html_url} | @json",
    ]
    assert kwargs == {"cwd": "/repo", "capture_output": True, "text": True, "check": True, "timeout": 60}


def test_the_pass_reads_github_at_most_once_per_refresh_interval(swarm):
    store, config = swarm
    calls = []
    defects.refresh("sw", config, store, defects.REFRESH_MS, run=_gh(calls))
    read = len(calls)
    assert read
    defects.refresh("sw", config, store, 2 * defects.REFRESH_MS - 1, run=_gh(calls))
    assert len(calls) == read


def test_a_run_of_exactly_fifteen_minutes_is_inside_budget(swarm):
    store, config = swarm
    calls = []
    defects.refresh("sw", config, store, NOW_MS, run=_gh(calls, [_run(7, "00:00", "15:00")]))
    assert _job_reads(calls) == []
    assert defects.defect(_run(1, "00:00", "20:00"), _jobs(1, "15:00")) is None


def test_the_gate_itself_is_never_named_the_slowest_stage():
    jobs = [_job("kind-due", "00:05", "00:20"), _job("Gate — Required", "00:00", "16:00")]
    text = defects.defect(_run(1, "00:00", "16:00"), jobs)
    assert "slowest stage kind-due took 0 minutes 15 seconds against 1 minutes." in text


def test_a_slowest_stage_without_a_budget_says_so():
    jobs = [_job("brand-new", "00:05", "14:00"), _job("Gate — Required", "14:00", "16:00")]
    text = defects.defect(_run(1, "00:00", "16:00"), jobs)
    assert "slowest stage brand-new took 13 minutes 55 seconds with no budget." in text


def test_a_skipped_gate_still_ends_the_measured_run():
    gate = {**_job("Gate — Required", "14:10", "16:08"), "conclusion": "skipped"}
    assert defects.defect(RUNS[0], [*JOBS[1][:2], gate]) == TEXT


def test_a_failed_read_files_nothing_and_retries_next_interval(swarm, capsys):
    store, config = swarm
    LISTED["broken"]["pull_request"] = subprocess.CalledProcessError(1, ["gh"], "", "HTTP 502")
    assert defects.refresh("sw", config, store, NOW_MS, run=_gh([])) == []
    assert _found(store) is None
    assert "ci budget skipped reading Tests runs: HTTP 502" in capsys.readouterr().err
    del LISTED["broken"]["pull_request"]
    defects.refresh("sw", config, store, NOW_MS + defects.REFRESH_MS, run=_gh([]))
    assert _found(store)["fired"] == 1


def test_a_malformed_run_record_does_not_stop_the_pass(swarm, capsys):
    store, config = swarm
    broken = {"id": 9, "event": "pull_request", "status": "completed", "conclusion": "success", "head_branch": "e"}
    defects.refresh("sw", config, store, NOW_MS, run=_gh([], [broken, *RUNS]))
    assert _found(store)["fired"] == 1
    assert "ci budget skipped one Tests run: 'updated_at'" in capsys.readouterr().err


def test_one_run_whose_jobs_cannot_be_read_does_not_hide_the_others(swarm, capsys):
    store, config = swarm
    calls = []
    healthy = _gh(calls)

    def run(command, **kwargs):
        if command[2].startswith("repos/{owner}/{repo}/actions/runs/1/"):
            raise subprocess.CalledProcessError(1, command, "", "HTTP 502")
        return healthy(command, **kwargs)

    defects.refresh("sw", config, store, NOW_MS, run=run)
    assert _found(store) is None
    assert "/runs/3/jobs" in _job_reads(calls)[-1]
    assert "ci budget skipped one Tests run: HTTP 502" in capsys.readouterr().err
    defects.refresh("sw", config, store, NOW_MS + defects.REFRESH_MS, run=healthy)
    assert _found(store)["fired"] == 1


def test_a_run_without_a_finished_gate_is_no_defect():
    assert defects.defect(RUNS[0], JOBS[1][:2]) is None


SINK = {metrics_outbox.URL_ENV: "http://ch", metrics_outbox.USER_ENV: "ins"}
FAILED_LOG = "2026-10-09T07:09:00.1Z FAILED tests/a_test.py::test_spool - AssertionError: assert '/tmp/p-3/x' == 'y'"


def _metered_run(run_id, event, branch, conclusion, updated):
    return {
        **_run(run_id, "00:30", updated, conclusion, branch),
        "event": event,
        "created_at": "2026-10-09T07:00:00Z",
        "run_attempt": 1,
        "head_sha": f"sha{run_id}",
    }


METERED_RUNS = [
    _metered_run(21, "pull_request", "eng-1", "failure", "12:00"),
    _metered_run(22, "workflow_dispatch", "dev", "success", "08:00"),
    _metered_run(23, "workflow_dispatch", "eng-2", "success", "08:00"),
]
METERED_JOBS = {
    21: [
        {**_job("unit (3.12, 1)", "00:40", "09:30", 21), "id": 211, "conclusion": "failure"},
        {**_job("Gate — Required", "10:00", "10:30", 21), "id": 212, "conclusion": "failure"},
    ],
    22: [{**_job("Gate — Required", "07:00", "07:30", 22), "id": 221}],
}


def _metered_gh(calls):
    LISTED["answer"] = lambda event: [
        r for r in METERED_RUNS if r["event"] == event and r["conclusion"] in ("success", "failure")
    ]

    def run(command, **kwargs):
        endpoint = command[2]
        calls.append(endpoint)
        if endpoint.endswith("/logs"):
            return subprocess.CompletedProcess(command, 0, FAILED_LOG, "")
        run_id = int(endpoint.split("/runs/")[1].split("/")[0])
        return subprocess.CompletedProcess(command, 0, "\n".join(json.dumps(j) for j in METERED_JOBS[run_id]), "")

    return run


@pytest.fixture
def sink(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(metrics_outbox, "spool_path", lambda: tmp_path / "outbox.sqlite")
    monkeypatch.setattr(metrics_outbox, "post", lambda s, query, body: sent.append((query, body)) or True)
    return sent


def _inserted(sent, table):
    return [
        json.loads(line)
        for query, body in sent
        if query == f"INSERT INTO swarm.{table} FORMAT JSONEachRow"
        for line in body.decode().splitlines()
    ]


def test_with_the_sink_set_each_finished_pull_request_and_dev_push_run_is_metered_once(swarm, sink):
    store, config = swarm
    calls = []
    assert defects.refresh("sw", config, store, NOW_MS, run=_metered_gh(calls), environ=SINK) == []
    assert [(r["run_id"], r["event"], r["run_s"]) for r in _inserted(sink, "ci_runs")] == [
        (22, "workflow_dispatch", 420.0),
        (21, "pull_request", 600.0),
    ]
    stages = [(r["run_id"], r["stage"]) for r in _inserted(sink, "ci_stages")]
    assert sorted(stages) == [(21, "gate-required"), (21, "unit"), (22, "gate-required")]
    (failure,) = _inserted(sink, "ci_failures")
    assert (failure["test_id"], failure["job"]) == ("tests/a_test.py::test_spool", "unit (3.12, 1)")
    assert [c for c in calls if c.endswith("/logs")] == ["repos/{owner}/{repo}/actions/jobs/211/logs"]
    assert store.redis.exists(defects.key("sw", "metered", "21", "1"), defects.key("sw", "metered", "22", "1")) == 2
    assert 0 < store.redis.ttl(defects.key("sw", "metered", "21", "1")) <= defects.SEEN_TTL_S

    reads = len(calls)
    defects.refresh("sw", config, store, NOW_MS + defects.REFRESH_MS, run=_metered_gh(calls), environ=SINK)
    assert [c for c in calls[reads:] if "/jobs" in c] == []


def test_a_run_over_budget_reads_its_jobs_once_for_the_defect_and_the_rows(swarm, sink, listing):
    store, config = swarm
    calls = []
    actions = defects.refresh("sw", config, store, NOW_MS, run=_gh(calls), environ=SINK)
    assert _job_reads(calls).count("repos/{owner}/{repo}/actions/runs/1/jobs?per_page=100") == 1
    assert actions == ["updated the standing ci overrun finding for a pull request Tests run over fifteen minutes"]
    since_s = NOW_MS / 1000 - defects.WINDOW_S
    assert [read for read in listing if read[2] == "workflow_dispatch"] == [("/repo", since_s, "workflow_dispatch")]


def test_without_the_sink_no_push_runs_or_logs_are_read(swarm, listing):
    store, config = swarm
    calls = []
    defects.refresh("sw", config, store, NOW_MS, run=_metered_gh(calls), environ={})
    assert [read[2] for read in listing] == ["pull_request"]
    assert [c for c in calls if c.endswith("/logs") or "/runs/22/" in c] == []
    assert not store.redis.keys(defects.key("sw", "metered", "*"))


def test_a_run_whose_log_cannot_be_read_is_metered_on_a_later_pass(swarm, sink, capsys):
    store, config = swarm
    healthy = _metered_gh([])

    def broken(command, **kwargs):
        if command[2].endswith("/logs"):
            raise subprocess.CalledProcessError(1, command, stderr="HTTP 502")
        return healthy(command, **kwargs)

    defects.refresh("sw", config, store, NOW_MS, run=broken, environ=SINK)
    assert "ci budget skipped metering one Tests run: HTTP 502" in capsys.readouterr().err
    assert [r["run_id"] for r in _inserted(sink, "ci_runs")] == [22]
    defects.refresh("sw", config, store, NOW_MS + defects.REFRESH_MS, run=healthy, environ=SINK)
    assert [r["run_id"] for r in _inserted(sink, "ci_runs")] == [22, 21]


def test_rows_the_outbox_cannot_take_leave_their_runs_unmetered(swarm, monkeypatch, tmp_path):
    store, config = swarm
    blocker = tmp_path / "file"
    blocker.write_text("")
    monkeypatch.setattr(metrics_outbox, "spool_path", lambda: blocker / "outbox.sqlite")
    actions = defects.refresh("sw", config, store, NOW_MS, run=_metered_gh([]), environ=SINK)
    assert len(actions) == 1 and actions[0].startswith("metrics outbox failed:")
    assert not store.redis.keys(defects.key("sw", "metered", "*"))


def test_a_failed_job_log_is_read_from_the_repository(swarm, sink):
    store, config = swarm
    seen = []
    healthy = _metered_gh([])

    def run(command, **kwargs):
        if command[2].endswith("/logs"):
            seen.append((command, kwargs))
        return healthy(command, **kwargs)

    defects.refresh("sw", config, store, NOW_MS, run=run, environ=SINK)
    assert seen == [
        (
            ["gh", "api", "repos/{owner}/{repo}/actions/jobs/211/logs", "--allow-escape-sequences"],
            {"cwd": "/repo", "capture_output": True, "text": True, "check": True, "timeout": 60},
        )
    ]


@pytest.mark.feature("refresh-job-no-checkout")
def test_every_read_of_a_repository_given_by_name_names_it_and_enters_no_folder(
    swarm: tuple[SimpleNamespace, SimpleNamespace], sink: object
) -> None:
    store, _ = swarm
    calls: list[dict[str, Any]] = []
    healthy = _metered_gh([])

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(kwargs)
        return healthy(command, **kwargs)

    defects.refresh("sw", cast(Any, SimpleNamespace(repo="o/r")), cast(Any, store), NOW_MS, run=run, environ=SINK)
    assert calls
    assert all("cwd" not in kwargs and kwargs["env"]["GH_REPO"] == "o/r" for kwargs in calls)


def test_dev_push_runs_that_cannot_be_read_leave_pull_request_runs_metered(swarm, sink, capsys):
    store, config = swarm
    LISTED["broken"]["workflow_dispatch"] = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 503")
    defects.refresh("sw", config, store, NOW_MS, run=_metered_gh([]), environ=SINK)
    assert "ci budget skipped reading dev gate Tests runs: HTTP 503" in capsys.readouterr().err
    assert [r["run_id"] for r in _inserted(sink, "ci_runs")] == [21]


def test_a_run_whose_rows_break_their_table_is_skipped_and_the_rest_ship(swarm, sink, capsys, monkeypatch):
    store, config = swarm
    monkeypatch.setitem(METERED_RUNS[0], "head_branch", None)
    assert defects.refresh("sw", config, store, NOW_MS, run=_metered_gh([]), environ=SINK) == []
    assert "ci budget skipped metering one Tests run: ci_runs.branch must be String" in capsys.readouterr().err
    assert [r["run_id"] for r in _inserted(sink, "ci_runs")] == [22]


def test_each_pass_meters_at_most_a_batch_of_runs(swarm, sink, monkeypatch):
    store, config = swarm
    monkeypatch.setattr(defects, "METER_BATCH", 1)
    defects.refresh("sw", config, store, NOW_MS, run=_metered_gh([]), environ=SINK)
    assert [r["run_id"] for r in _inserted(sink, "ci_runs")] == [21]
    defects.refresh("sw", config, store, NOW_MS + defects.REFRESH_MS, run=_metered_gh([]), environ=SINK)
    assert [r["run_id"] for r in _inserted(sink, "ci_runs")] == [21, 22]


def test_with_the_sink_set_finished_merge_group_runs_are_metered_as_the_queue_tier(swarm, sink, monkeypatch):
    store, config = swarm
    group = _metered_run(24, "merge_group", "gh-readonly-queue/dev/pr-5-sha", "success", "09:00")
    monkeypatch.setitem(globals(), "METERED_RUNS", [*METERED_RUNS, group])
    monkeypatch.setitem(METERED_JOBS, 24, [{**_job("Gate — Required", "07:00", "07:30", 24), "id": 241}])
    calls = []
    defects.refresh("sw", config, store, NOW_MS, run=_metered_gh(calls), environ=SINK)
    assert (24, "merge_group") in [(r["run_id"], r["event"]) for r in _inserted(sink, "ci_runs")]
    assert (24, "gate-required") in [(r["run_id"], r["stage"]) for r in _inserted(sink, "ci_stages")]


def test_merge_group_runs_are_read_from_the_swarm_repo_and_a_failed_read_is_named(swarm, sink, capsys, listing):
    store, config = swarm
    LISTED["broken"]["merge_group"] = subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 503")
    defects.refresh("sw", config, store, NOW_MS, run=_metered_gh([]), environ=SINK)
    since_s = NOW_MS / 1000 - defects.WINDOW_S
    assert [read for read in listing if read[2] == "merge_group"] == [("/repo", since_s, "merge_group")]
    assert "ci budget skipped reading merge queue Tests runs: HTTP 503" in capsys.readouterr().err
    assert [r["run_id"] for r in _inserted(sink, "ci_runs")] == [22, 21]
