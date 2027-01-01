import json
import subprocess
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.swarm import dev_red
from scripts.swarm.store import PREFIX, RedisStore
from tests.swarm.test_tick import FakeLedger

ENDPOINTS = [
    f"repos/{{owner}}/{{repo}}/actions/workflows/test.yml/runs?branch=dev&event=workflow_dispatch&status={conclusion}&per_page=20"
    for conclusion in ("failure", "success")
]
JQ = (
    '.workflow_runs[] | {id, conclusion, head_sha: (((.display_title // "") '
    '| capture("^Tests of (?<head>[0-9a-f]{40}) since ") | .head) // .head_sha), html_url} | @json'
)
GREEN = [{"id": 42, "conclusion": "success"}]


def gh(runs, calls):
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(r) for r in runs), "")

    return run


@pytest.fixture
def swarm():
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    ledger = FakeLedger([{"id": "t1", "state": "blocked", "claimed_by": "engineer@a1b2c3-0001"}])
    ledger.comments = []
    ledger.comment = lambda slug, task, text, by: ledger.comments.append((slug, task, text, by))
    return store, SimpleNamespace(repo="/repo"), ledger


def test_the_record_key_sits_under_the_swarm_prefix():
    assert dev_red.key("sw") == f"{PREFIX}:sw:dev-red"


def test_latest_reads_finished_dev_push_runs_of_tests_and_takes_the_newest():
    calls = []
    runs = [
        {"id": 5, "conclusion": "failure"},
        {"id": 9, "conclusion": "cancelled"},
        {"id": 7, "conclusion": "success"},
    ]
    assert dev_red.latest("/repo", gh(runs, calls)) == {"id": 7, "conclusion": "success"}
    assert calls == [
        (
            ["gh", "api", endpoint, "--jq", JQ],
            {"cwd": "/repo", "capture_output": True, "text": True, "check": True, "timeout": 60},
        )
        for endpoint in ENDPOINTS
    ]


@pytest.mark.feature("gate-readers-know-reservation")
@pytest.mark.parametrize("newest", ["success", "failure"])
def test_latest_finds_the_newest_finished_gate_behind_more_skipped_first_attempts_than_a_page_holds(
    newest: str,
) -> None:
    held = [{"id": number, "conclusion": "skipped"} for number in range(300, 100, -1)]
    gate = {"id": 42, "conclusion": newest}
    runs = [*held, gate, {"id": 41, "conclusion": "failure"}, {"id": 40, "conclusion": "success"}]

    def run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        query = parse_qs(urlsplit(argv[2]).query)
        found = [row for row in runs if query["status"][0] in ("completed", row["conclusion"])]
        page = found[: int(query["per_page"][0])]
        return subprocess.CompletedProcess(argv, 0, "\n".join(json.dumps(row) for row in page), "")

    assert dev_red.latest("/repo", run) == gate


def test_latest_is_none_without_a_finished_run():
    assert dev_red.latest("/repo", gh([{"id": 9, "conclusion": "cancelled"}], [])) is None


def test_failing_run_names_the_red_dev_run():
    runs = [{"id": 41, "conclusion": "failure"}, {"id": 40, "conclusion": "success"}]
    assert dev_red.failing_run("/repo", gh(runs, [])) == 41


@pytest.mark.parametrize("runs", [[], [{"id": 42, "conclusion": "success"}, {"id": 41, "conclusion": "failure"}]])
def test_failing_run_is_none_when_dev_is_not_red(runs):
    assert dev_red.failing_run("/repo", gh(runs, [])) is None


@pytest.mark.feature("mutation-beside-release")
@pytest.mark.parametrize(
    ("extra", "promote", "red"),
    [
        ([], "success", False),
        ([], "skipped", True),
        ([{"name": "lint", "conclusion": "failure"}], "success", True),
    ],
)
def test_a_run_that_promoted_with_its_gate_summary_red_by_mutation_alone_is_not_red(
    extra: list[dict[str, str]], promote: str, red: bool
) -> None:
    jobs = [
        {"name": "mutation-stats (2)", "conclusion": "failure"},
        {"name": "Gate — Required", "conclusion": "failure"},
        *extra,
    ]
    title = f"Release of {'c' * 40} from gate"
    releases = [
        {"id": 92, "status": "completed", "conclusion": promote, "display_title": f"{title} 41"},
        {"id": 91, "status": "completed", "conclusion": "failure", "display_title": f"{title} 41"},
        {"id": 93, "status": "completed", "conclusion": "success", "display_title": f"{title} 141"},
        {"id": 94, "status": "completed", "conclusion": "success", "display_title": None},
    ]

    def run(argv: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        if "/promote.yml/" in argv[2]:
            query, given = argv[argv.index("--jq") + 1], json.dumps({"workflow_runs": releases})
            listed = subprocess.run(["jq", "-r", query], input=given, capture_output=True, text=True, check=True)
            return subprocess.CompletedProcess(argv, 0, listed.stdout, "")
        if "/jobs?" not in argv[2]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"id": 41, "conclusion": "failure"}), "")
        assert argv[2].endswith("/runs/41/jobs?per_page=50")
        query = argv[argv.index("--jq") + 1]
        given = json.dumps({"jobs": jobs})
        answer = subprocess.run(["jq", "-r", query], input=given, capture_output=True, text=True, check=True)
        return subprocess.CompletedProcess(argv, 0, answer.stdout, "")

    assert dev_red.failing_run("/repo", run) == (41 if red else None)


def test_hold_records_a_run_and_clears_on_none(swarm):
    store, _, _ = swarm
    dev_red.hold(store.redis, "sw", "t1", 41)
    dev_red.hold(store.redis, "sw", "t2", 41)
    assert store.redis.hgetall(dev_red.key("sw")) == {"t1": "41", "t2": "41"}
    dev_red.hold(store.redis, "sw", "t1", None)
    assert store.redis.hgetall(dev_red.key("sw")) == {"t2": "41"}


def test_no_record_reads_nothing(swarm):
    store, config, ledger = swarm
    calls = []
    assert dev_red.reopen_pass("sw", config, store, ledger, ledger.rows, gh(GREEN, calls)) == []
    assert calls == []


@pytest.mark.parametrize("runs", [GREEN, [{"id": 41, "conclusion": "success"}]])
def test_a_green_dev_run_at_or_after_the_red_one_reopens_the_task_and_comments(swarm, runs):
    store, config, ledger = swarm
    store.redis.hset(dev_red.key("sw"), "t1", "41")
    store.redis.hset(store.key("sw", "started-lives"), "t1", 3)
    calls = []
    assert dev_red.reopen_pass("sw", config, store, ledger, ledger.rows, gh(runs, calls)) == [
        "task t1 reopened, dev Tests passed after the red run that blocked it"
    ]
    assert [kwargs["cwd"] for _, kwargs in calls] == ["/repo", "/repo"]
    assert (ledger.rows["t1"]["state"], ledger.rows["t1"]["claimed_by"]) == ("open", "")
    assert ledger.comments == [("sw", "t1", dev_red.REOPENED, "swarm")]
    assert (
        dev_red.REOPENED == "Dev Tests passed again after the red run that blocked this task, so the swarm reopened it."
    )
    assert store.redis.hgetall(dev_red.key("sw")) == {}
    assert store.claims("sw", "t1") == 3


@pytest.mark.parametrize(
    "runs",
    [
        [{"id": 41, "conclusion": "failure"}],
        [{"id": 43, "conclusion": "failure"}, {"id": 42, "conclusion": "success"}],
        [{"id": 40, "conclusion": "success"}],
        [],
    ],
)
def test_the_task_stays_blocked_while_dev_is_red(swarm, runs):
    store, config, ledger = swarm
    store.redis.hset(dev_red.key("sw"), "t1", "41")
    assert dev_red.reopen_pass("sw", config, store, ledger, ledger.rows, gh(runs, [])) == []
    assert ledger.rows["t1"]["state"] == "blocked"
    assert ledger.comments == []
    assert store.redis.hgetall(dev_red.key("sw")) == {"t1": "41"}


@pytest.mark.parametrize("runs", [[{"id": 2, "conclusion": "failure"}], []])
def test_no_green_run_reopens_even_the_lowest_red_run(swarm, runs):
    store, config, ledger = swarm
    store.redis.hset(dev_red.key("sw"), "t1", "1")
    assert dev_red.reopen_pass("sw", config, store, ledger, ledger.rows, gh(runs, [])) == []
    assert ledger.rows["t1"]["state"] == "blocked"


@pytest.mark.parametrize("state", ["open", "claimed", "done"])
def test_a_task_no_longer_blocked_loses_its_record_without_a_read(swarm, state):
    store, config, ledger = swarm
    ledger.rows["t1"]["state"] = state
    store.redis.hset(dev_red.key("sw"), mapping={"t1": "41", "gone": "41"})
    calls = []
    assert dev_red.reopen_pass("sw", config, store, ledger, ledger.rows, gh(GREEN, calls)) == []
    assert calls == []
    assert ledger.rows["t1"]["state"] == state
    assert ledger.comments == []
    assert store.redis.hgetall(dev_red.key("sw")) == {}


def test_a_lost_reopen_race_leaves_no_comment_and_no_refund(swarm):
    store, config, ledger = swarm
    store.redis.hset(dev_red.key("sw"), "t1", "41")
    store.redis.hset(store.key("sw", "started-lives"), "t1", 3)
    update = ledger.update_task

    def raced(slug, task_id, fields, by="swarm", if_state=()):
        assert if_state == ("blocked",)
        ledger.rows[task_id]["state"] = "done"
        return update(slug, task_id, fields, by, if_state)

    ledger.update_task = raced
    assert dev_red.reopen_pass("sw", config, store, ledger, ledger.rows, gh(GREEN, [])) == []
    assert ledger.rows["t1"]["state"] == "done"
    assert ledger.comments == []
    assert store.redis.hgetall(dev_red.key("sw")) == {}
    assert store.claims("sw", "t1") == 3


@pytest.mark.parametrize(
    "error, said",
    [
        (subprocess.CalledProcessError(1, ["gh"], stderr="gh: offline"), "gh: offline"),
        (FileNotFoundError("no gh"), "no gh"),
        (ValueError("bad json"), "bad json"),
        (KeyError("conclusion"), "'conclusion'"),
    ],
)
def test_a_failed_read_keeps_the_record_and_says_why(swarm, capsys, error, said):
    store, config, ledger = swarm
    store.redis.hset(dev_red.key("sw"), "t1", "41")

    def broken(argv, **kwargs):
        raise error

    assert dev_red.reopen_pass("sw", config, store, ledger, ledger.rows, broken) == []
    assert capsys.readouterr().err == f"dev red reopen skipped, reading dev Tests runs failed: {said}\n"
    assert ledger.rows["t1"]["state"] == "blocked"
    assert store.redis.hgetall(dev_red.key("sw")) == {"t1": "41"}
