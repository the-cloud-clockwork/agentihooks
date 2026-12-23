import json
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import cli, ledger_events, live_binding, status
from scripts.swarm.health import checks
from scripts.swarm.health.findings import Finding
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.adapters.fakes import FakeSourceControl
from scripts.tick.ports.source_control import ChangeRef, CheckState
from tests.swarm.test_cli import _findings, _idle_finding, env, run

PULL = "https://github.com/o/r/pull/7"
NOTICED = "https://github.com/o/r/pull/8"
_fixture = env


@pytest.mark.parametrize(
    "results,pending,passing",
    [
        ([], False, False),
        (["SUCCESS"], False, True),
        (["SUCCESS", "SKIPPED"], False, True),
        (["SUCCESS", "NEUTRAL"], False, True),
        (["SKIPPED"], False, False),
        (["FAILURE"], False, False),
        (["SUCCESS", None], True, False),
        (["FAILURE", "PENDING"], True, False),
        (["EXPECTED"], True, False),
    ],
)
@pytest.mark.parametrize("result_key", ["conclusion", "state"])
def test_pull_snapshot_retains_pending_and_passing_check_states(results, pending, passing, result_key):
    raw = {
        "state": "OPEN",
        "commits": [],
        "statusCheckRollup": [{"name": f"check_{index}", result_key: result} for index, result in enumerate(results)],
    }
    found = ledger_events.pull_request(raw)
    assert (found.checks_pending, found.checks_passed) == (pending, passing)


@pytest.mark.parametrize(
    "states,pending,passing",
    [
        (["SUCCESS"], False, True),
        (["PENDING"], True, False),
        (["EXPECTED"], True, False),
        (["SUCCESS", "ERROR"], False, False),
        (["SUCCESS", "PENDING"], True, False),
    ],
)
def test_legacy_status_contexts_retain_check_state_flags(states, pending, passing):
    raw = {
        "state": "OPEN",
        "commits": [],
        "statusCheckRollup": [{"context": f"legacy_{i}", "state": value} for i, value in enumerate(states)],
    }
    found = ledger_events.pull_request(raw)
    assert (found.checks_pending, found.checks_passed) == (pending, passing)


@pytest.mark.parametrize(
    "pending,passing,autonomy,idle",
    [
        (True, False, "full", False),
        (False, True, "full", True),
        (False, True, "assist", False),
        (False, False, "full", True),
    ],
)
def test_tick_findings_preserve_check_waits_without_reading_github(monkeypatch, pending, passing, autonomy, idle):
    import fakeredis

    now = 2_000_000
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, autonomy=autonomy)
    store.create(config)
    store.put_agent("sw", AgentRecord("eng-1@sw", "eng", "t1", started_at=now, idle_ticks=4))
    store.redis.set(store.key("sw", "merge-stall"), json.dumps({"tried": now, "queue": 0}))
    monkeypatch.setattr(status, "now_ms", lambda: now)

    def forbidden(*args, **kwargs):
        raise AssertionError("Findings started another GitHub read after the tick had already read its checks")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    tasks = [{"id": "t1", "title": "Deliver checks", "state": "pr", "pr_url": "https://github.com/o/r/pull/1"}]
    snapshot = SimpleNamespace(checks_pending=pending, checks_passed=passing)

    found = status.findings(store, "sw", config, tasks, [], view=lambda url: snapshot)

    assert any(row["kind"] == "idle with claim" for row in found) is idle


def test_cli_findings_reuse_existing_scoped_check_cache_without_an_injected_view(monkeypatch):
    import fakeredis

    now = 2_000_000
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    config = SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, autonomy="full")
    store.create(config)
    store.put_agent("sw", AgentRecord("eng-1@sw", "eng", "t1", started_at=now, idle_ticks=4))
    url = "https://github.com/o/r/pull/1"
    prefix = store.key("sw", "checks")
    store.redis.set(f"{prefix}:{url}", "1")
    store.redis.set(f"{prefix}:green:{url}", "0")
    store.redis.set(store.key("sw", "merge-stall"), json.dumps({"tried": now, "queue": 0}))
    monkeypatch.setattr(status, "now_ms", lambda: now)

    def forbidden(*args, **kwargs):
        raise AssertionError("Known scoped checks were read again")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    tasks = [{"id": "t1", "title": "Deliver checks", "state": "pr", "pr_url": url}]
    assert not any(row["kind"] == "idle with claim" for row in status.findings(store, "sw", config, tasks, []))


def test_slow_merge_observation_is_bounded_and_keeps_the_existing_finding(monkeypatch):
    import time
    from datetime import datetime, timezone

    import fakeredis

    from scripts.swarm.health import merge_stall

    now, elapsed = 1_800_000_000_000, [0.0]
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    old = {
        "tried": 0,
        "queue": 2,
        "merged": now - 2 * merge_stall.HOUR_MS,
        "at": now,
        "repo": "o/r",
        "failed": "Previous check (2 runs)",
    }
    store.redis.set(store.key("sw", "merge-stall"), json.dumps(old))
    monkeypatch.setattr(time, "monotonic", lambda: elapsed[0])
    stamp = datetime.fromtimestamp(old["merged"] / 1000, timezone.utc).isoformat()

    def run(command, **kwargs):
        wait = min(14, kwargs["timeout"])
        elapsed[0] += wait
        if wait < 14:
            raise subprocess.TimeoutExpired(command, wait)
        if command[1:3] == ["repo", "view"]:
            data = {"nameWithOwner": "o/r"}
        elif command[2] == "graphql":
            data = {
                "data": {
                    "repository": {
                        "mergeQueue": {"entries": {"totalCount": 2}},
                        "pullRequests": {
                            "nodes": [{"mergedAt": stamp, "updatedAt": stamp}],
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                        },
                    }
                }
            }
        elif "/jobs?" in command[2]:
            data = {"jobs": [{"name": "Lint", "conclusion": "failure"}]}
        else:
            data = {"workflow_runs": [{"id": 1, "conclusion": "failure"}]}
        return subprocess.CompletedProcess(command, 0, json.dumps(data), "")

    monkeypatch.setattr(subprocess, "run", run)
    found = merge_stall.findings(store, "sw", "/repo", now)

    assert elapsed[0] < 30, f"Merge observation held findings for {elapsed[0]} seconds"
    assert len(found) == 1 and found[0].kind == "merge stall"
    assert "Previous check (2 runs)" in " ".join(found[0].evidence)


def _no_live_read(pr_url: str) -> NoReturn:
    raise AssertionError(f"swarm status read the checks of {pr_url} live from GitHub")


def _batched(ledger: Any, monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    reads: list[list[str]] = []

    def views(urls: list[str], source: object = None, cache: object = None, ttl: float = 0) -> dict[str, Any]:
        reads.append(list(urls))
        return {url: ledger.pulls.get(url) for url in urls}

    monkeypatch.setattr(ledger_events, "views", views)
    monkeypatch.setattr(ledger_events, "view", _no_live_read)
    monkeypatch.setattr(checks.stack, "source_control", _no_live_read)
    return reads


def _snapshot(results: list[str | None]) -> ledger_events.PullRequest:
    rollup = [{"name": f"check_{i}", "conclusion": result} for i, result in enumerate(results)]
    return ledger_events.pull_request({"state": "OPEN", "commits": [], "statusCheckRollup": rollup})


def _shown(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = ("id", "kind", "subject", "summary", "evidence", "threshold")
    return [{key: row.get(key) for key in keys} for row in json.loads(json.dumps(rows))]


def _kinds(output: str, capsys: pytest.CaptureFixture[str]) -> list[str]:
    if output == "json":
        return [row["kind"] for row in _findings(capsys)]
    assert run("sw", "status") == 0
    lines = capsys.readouterr().out.splitlines()
    counts = [line.split("  ")[1:] for line in lines if line.startswith("findings  ")]
    return [count.rsplit(" ", 1)[0] for row in counts for count in row]


@pytest.mark.feature("swarm-status-pull-view-no-live-checks")
@pytest.mark.parametrize("output", ["plain", "json"])
@pytest.mark.parametrize("pending", [True, False])
def test_status_command_builds_findings_from_the_pull_request_view_without_reading_checks(
    env: tuple[RedisStore, Any, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    output: str,
    pending: bool,
) -> None:
    _, ledger, _ = env
    _idle_finding(env, monkeypatch, tmp_path)
    ledger.rows["t1"].update(state="pr", pr_url=PULL)
    ledger.pulls[PULL] = ledger_events.PullRequest("OPEN", None, None, False, checks_pending=pending)
    reads = _batched(ledger, monkeypatch)

    assert ("idle with claim" in _kinds(output, capsys)) is not pending
    assert reads == [[PULL]]


def _check_state(index: int, result: str | None) -> CheckState:
    return CheckState(f"check_{index}", "in_progress" if result is None else "completed", result and result.lower(), "")


@pytest.mark.feature("swarm-status-pull-view-matches-live")
@pytest.mark.parametrize(
    ("results", "autonomy"),
    [
        (["SUCCESS"], "full"),
        (["SUCCESS"], "assist"),
        (["SUCCESS", None], "full"),
        (["SUCCESS", None], "assist"),
        (["FAILURE"], "full"),
        (["FAILURE"], "assist"),
        ([], "full"),
        ([], "assist"),
        (["SUCCESS", "SKIPPED"], "full"),
    ],
)
def test_status_findings_from_the_pull_request_view_match_the_live_reads(
    env: tuple[RedisStore, Any, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    results: list[str | None],
    autonomy: str,
) -> None:
    store, ledger, _ = env
    _idle_finding(env, monkeypatch, tmp_path)
    run("sw", "set", f"autonomy={autonomy}")
    capsys.readouterr()
    ledger.rows["t1"].update(state="pr", pr_url=PULL)
    port = FakeSourceControl({"checks": tuple(_check_state(i, result) for i, result in enumerate(results))})
    monkeypatch.setattr(checks.stack, "source_control", lambda pr_url: (port, ChangeRef("o/r", 7)))
    doc = ledger.state("sw")
    live = status.findings(store, "sw", store.config("sw"), doc["tasks"], ledger.events("sw"))
    assert port.calls
    for key in store.redis.scan_iter(f"{store.key('sw', 'checks')}:*"):
        store.redis.delete(key)
    ledger.pulls[PULL] = _snapshot(results)
    _batched(ledger, monkeypatch)

    assert _shown(_findings(capsys)) == _shown(live)


@pytest.mark.feature("swarm-status-pull-view-matches-live")
@pytest.mark.parametrize("ignored", ["SKIPPED", "NEUTRAL"])
def test_status_under_approval_counts_passed_checks_with_a_skipped_one_as_waiting_like_the_tick(
    env: tuple[RedisStore, Any, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    ignored: str,
) -> None:
    _, ledger, _ = env
    _idle_finding(env, monkeypatch, tmp_path)
    run("sw", "set", "autonomy=assist")
    ledger.rows["t1"].update(state="pr", pr_url=PULL)
    results: list[str | None] = ["SUCCESS", ignored]
    ledger.pulls[PULL] = _snapshot(results)
    live = tuple(_check_state(i, result) for i, result in enumerate(results))
    _batched(ledger, monkeypatch)

    assert checks.pending(PULL, read=lambda url: live, approval=True) is False
    assert checks.from_view(ledger.pulls.get, approval=True)[0](PULL) is True
    assert _findings(capsys) == []


@pytest.mark.feature("swarm-status-pull-view-no-live-checks")
def test_status_view_reads_an_open_red_notice_pull_request_in_the_same_batch(
    env: tuple[RedisStore, Any, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    store, ledger, _ = env
    _idle_finding(env, monkeypatch, tmp_path)
    ledger.rows["t1"].update(state="pr", pr_url=PULL)
    notice = InboxStore(store.redis).send("swarm", "engineer@a1b2c3-0001", "checks went red")
    store.redis.hset(store.key("sw", "red-notices"), notice.id, NOTICED)
    reads = _batched(ledger, monkeypatch)

    _findings(capsys)

    assert reads == [[PULL, NOTICED]]


@pytest.mark.feature("swarm-status-reads-at-once")
def test_plain_status_runs_its_slow_reads_at_the_same_time_and_prints_each_answer(
    env: tuple[RedisStore, Any, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    store, ledger, _ = env
    _idle_finding(env, monkeypatch, tmp_path)
    capsys.readouterr()
    together, met = threading.Barrier(4, timeout=5), set[str]()

    def meeting(name: str, read: Callable[..., Any]) -> Callable[..., Any]:
        def call(*args: Any, **kwargs: Any) -> Any:
            if name not in met:
                met.add(name)
                together.wait()
            return read(*args, **kwargs)

        return call

    monkeypatch.setattr(ledger, "state", meeting("ledger", ledger.state))
    monkeypatch.setattr(ledger, "events", meeting("events", ledger.events))
    monkeypatch.setattr(cli, "live_agents", meeting("agents", lambda *_: store.agents("sw")))
    monkeypatch.setattr(cli, "hive_admission", meeting("admission", lambda *_: {"lines": ["hive room line"]}))

    cli.cmd_status(store, SimpleNamespace(slug="sw", json=False))

    shown = capsys.readouterr().out
    assert met == {"ledger", "events", "agents", "admission"}
    assert "hive room line" in shown.splitlines()
    assert "engineer@a1b2c3-0001\teng" in shown
    assert "findings  idle with claim 1" in shown.splitlines()


def _whole_reads(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The keys whose whole hash was read from here on, in one call or by scanning."""
    read, scan, keys = store.redis.hgetall, store.redis.hscan, list[str]()
    monkeypatch.setattr(store.redis, "hgetall", lambda key: keys.append(key) or read(key))
    monkeypatch.setattr(
        store.redis, "hscan", lambda key, *args, **kwargs: keys.append(key) or scan(key, *args, **kwargs)
    )
    return keys


@pytest.mark.feature("swarm-status-keyed-reads")
def test_showing_findings_reads_only_the_verdict_records_of_those_findings(
    env: tuple[RedisStore, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    board = status.verdict_store(store, "sw")
    judged, unjudged, fresh, earlier = (Finding("stall", name, "", (), "", 1) for name in ("a", "b", "c", "d"))
    board.visible([judged, unjudged, earlier], 1_000, 60_000)
    board.judge(judged.id, "false-positive", "on checks", "master", 1_000)
    whole = _whole_reads(store, monkeypatch)

    shown = board.visible([judged, unjudged, fresh], 2_000, 60_000)

    assert [(row["id"], row["seen_at"]) for row in shown] == [(unjudged.id, 1_000), (fresh.id, 2_000)]
    assert board.visible([], 2_000, 60_000) == []
    assert board.key not in whole


@pytest.mark.feature("swarm-status-keyed-reads")
def test_binding_findings_read_only_the_records_of_seated_agents(
    env: tuple[RedisStore, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    replaced = AgentRecord("engineer@a1b2c3-0001", "eng", "t1", started_at=1)
    seated = AgentRecord("engineer@a1b2c3-0002", "eng", "t1", started_at=2)
    unrecorded = AgentRecord("ci@a1b2c3-0003", "ci", "t2", started_at=2)
    for agent in (replaced, seated, unrecorded):
        store.put_agent("sw", agent)
    for agent in (replaced, seated):
        report = {"agent": agent.name, "differences": {"model": {"expected": "opus", "actual": "sonnet"}}}
        store.redis.hset(store.key("sw", "live-bindings"), agent.name, json.dumps(report))
    whole = _whole_reads(store, monkeypatch)

    found = live_binding.findings(store, "sw")

    assert [finding.subject for finding in found] == [f"{seated.name}/model"]
    assert store.key("sw", "live-bindings") not in whole


def test_plain_status_prints_the_task_counts_line(
    env: tuple[RedisStore, Any, Any],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _idle_finding(env, monkeypatch, tmp_path)
    capsys.readouterr()

    assert run("sw", "status") == 0
    assert "tasks  open 1  claimed 1  blocked 0  pr 0  done 0" in capsys.readouterr().out.splitlines()
