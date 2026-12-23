import json
from dataclasses import replace
from typing import Any

import pytest


@pytest.fixture(autouse=True)
def _every_running_report_is_live(monkeypatch):
    from scripts.hive import join_report

    monkeypatch.setattr(
        join_report,
        "running_executions",
        lambda redis, reports: {(report["slug"], report["execution_id"], report["generation"]) for report in reports},
    )


def passing():
    return dict.fromkeys(
        (
            "ledger_join",
            "ledger_write",
            "redis_claim",
            "redis_release",
            "redis_status",
            "redis_verdict",
            "transcript",
            "github",
            "profile",
            "settings",
            "pane",
            "started_at",
            "brain",
        ),
        True,
    )


def retry_report():
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", generation=3, hive="worker")
    report = join_report.start(
        redis,
        "swarm",
        agent,
        "session",
        {**passing(), "ledger_join": False, "ledger_write": False},
        {"home": "/render"},
        1000,
    )
    return redis, agent, report


def test_ledger_retry_cadence_preserves_required_failures_until_recovery(monkeypatch):
    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    calls = []
    checks = {"ledger_join": False, "ledger_write": False}
    monkeypatch.setattr(join_checks, "ledger_checks", lambda report: calls.append(report) or checks)
    boundary = before["started_at"] + 30_000
    join_report.retry_ledger(redis, agent, "session", boundary - 1)
    assert not calls
    join_report.retry_ledger(redis, agent, "session", boundary)
    failed = join_report.read(redis, agent)
    assert failed == {**before, "ledger_checked_at": boundary}
    assert len(calls) == 1
    join_report.retry_ledger(redis, agent, "session", boundary + 30_000 - 1)
    assert len(calls) == 1
    checks = {"ledger_join": True, "ledger_write": True}
    join_report.retry_ledger(redis, agent, "session", boundary + 30_000)
    recovered = join_report.read(redis, agent)
    assert recovered["grade"] == "complete"
    assert recovered["heartbeat_at"] == before["heartbeat_at"]
    assert recovered["context"] == before["context"]
    assert len(calls) == 2
    join_report.retry_ledger(redis, agent, "session", boundary + 2 * 30_000)
    assert len(calls) == 2


@pytest.mark.parametrize("change", [{"session_id": "other"}, {"generation": 4}, {"status": "ended"}, None])
def test_ledger_retry_rejects_a_replaced_or_ended_report(monkeypatch, change):
    from unittest.mock import Mock

    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    if change is None:
        redis.hdel(join_report.key("worker"), agent.execution_id)
    else:
        redis.hset(join_report.key("worker"), agent.execution_id, json.dumps({**before, **change}))
    probe = Mock(side_effect=AssertionError("a foreign or ended report cannot use this agent credential"))
    monkeypatch.setattr(join_checks, "ledger_checks", probe)
    join_report.retry_ledger(redis, agent, "session", 500000)
    probe.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [{"session_id": "replacement"}, {"generation": 4}, {"status": "ended"}, {"ledger_checked_at": 600000}, None],
)
def test_ledger_retry_does_not_overwrite_a_lifecycle_change_during_probe(monkeypatch, change):
    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    current = {**before, "ledger_checked_at": 500000, **(change or {})}

    def probe(report):
        assert report == {**before, "ledger_checked_at": 500000}
        if change is None:
            redis.hdel(join_report.key("worker"), agent.execution_id)
        else:
            redis.hset(join_report.key("worker"), agent.execution_id, json.dumps(current))
        return {"ledger_join": True, "ledger_write": True}

    monkeypatch.setattr(join_checks, "ledger_checks", probe)
    join_report.retry_ledger(redis, agent, "session", 500000)
    raw = redis.hget(join_report.key("worker"), agent.execution_id)
    assert (json.loads(raw) if raw else None) == (current if change is not None else None)


def test_ledger_retry_preserves_a_concurrent_heartbeat_and_success(monkeypatch):
    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    current = {
        **before,
        "heartbeat_at": 400000,
        "ledger_checked_at": 500000,
        "checks": {**before["checks"], "settings": False, "ledger_join": True},
    }

    def probe(report):
        assert report == {**before, "ledger_checked_at": 500000}
        redis.hset(join_report.key("worker"), agent.execution_id, json.dumps(current))
        return {"ledger_join": False, "ledger_write": True}

    monkeypatch.setattr(join_checks, "ledger_checks", probe)
    join_report.retry_ledger(redis, agent, "session", 500000)
    after = join_report.read(redis, agent)
    assert after == join_report.graded(
        {**current, "checks": {**current["checks"], "ledger_write": True}, "ledger_checked_at": 500000}
    )


def test_overlapping_ledger_retries_claim_one_probe_interval(monkeypatch):
    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    calls = []

    def probe(report):
        calls.append(report)
        assert report["ledger_checked_at"] == 500000
        join_report.retry_ledger(redis, agent, "session", 500001)
        return {"ledger_join": True, "ledger_write": True}

    monkeypatch.setattr(join_checks, "ledger_checks", probe)
    join_report.retry_ledger(redis, agent, "session", 500000)
    assert len(calls) == 1
    assert join_report.read(redis, agent)["grade"] == "complete"
    assert join_report.read(redis, agent)["started_at"] == before["started_at"]


@pytest.mark.parametrize("failure", ["ledger_join", "ledger_write"])
def test_one_remaining_ledger_failure_is_retried(monkeypatch, failure):
    from unittest.mock import Mock

    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    checks = {**passing(), failure: False}
    redis.hset(join_report.key("worker"), agent.execution_id, json.dumps({**before, "checks": checks}))
    probe = Mock(return_value={"ledger_join": True, "ledger_write": True})
    monkeypatch.setattr(join_checks, "ledger_checks", probe)
    join_report.retry_ledger(redis, agent, "session", 500000)
    probe.assert_called_once()
    assert join_report.read(redis, agent)["grade"] == "complete"


@pytest.mark.parametrize("conflict_on", [1, 2])
def test_ledger_retry_yields_to_a_transaction_conflict(monkeypatch, conflict_on):
    from unittest.mock import Mock

    from redis.exceptions import WatchError

    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    original = redis.pipeline
    calls = []

    def pipeline():
        pipe = original()
        calls.append(pipe)
        if len(calls) == conflict_on:
            monkeypatch.setattr(pipe, "execute", Mock(side_effect=WatchError))
        return pipe

    probe = Mock(return_value={"ledger_join": True, "ledger_write": True})
    monkeypatch.setattr(redis, "pipeline", pipeline)
    monkeypatch.setattr(join_checks, "ledger_checks", probe)
    join_report.retry_ledger(redis, agent, "session", 500000)
    assert probe.call_count == conflict_on - 1
    expected = before if conflict_on == 1 else {**before, "ledger_checked_at": 500000}
    assert join_report.read(redis, agent) == expected


@pytest.mark.parametrize("conflict_on", [1, 2])
def test_ledger_retry_watches_the_execution_report_key(monkeypatch, conflict_on):
    from unittest.mock import Mock

    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    original = redis.pipeline
    calls = []
    changed = {**before, "status": "ended"}
    if conflict_on == 2:
        changed["ledger_checked_at"] = 500000

    def pipeline():
        pipe = original()
        calls.append(pipe)
        if len(calls) == conflict_on:
            original_multi = pipe.multi

            def mutate_before_transaction():
                redis.hset(join_report.key("worker"), agent.execution_id, json.dumps(changed))
                return original_multi()

            monkeypatch.setattr(pipe, "multi", mutate_before_transaction)
        return pipe

    probe = Mock(return_value={"ledger_join": True, "ledger_write": True})
    monkeypatch.setattr(redis, "pipeline", pipeline)
    monkeypatch.setattr(join_checks, "ledger_checks", probe)
    join_report.retry_ledger(redis, agent, "session", 500000)
    assert probe.call_count == conflict_on - 1
    assert join_report.read(redis, agent) == changed


@pytest.mark.parametrize(
    ("missing", "grade"),
    [((), "complete"), (("brain",), "partial"), (("ledger_write",), "failed"), (("brain", "pane"), "failed")],
)
def test_grade_retains_every_miss(missing, grade):
    from scripts.hive import join_report

    checks = passing()
    checks.update(dict.fromkeys(missing, False))
    report = join_report.graded({"checks": checks})
    assert report["grade"] == grade
    assert report["misses"] == {name: {"required": name != "brain"} for name in missing}


def test_missing_required_check_cannot_grade_complete():
    from scripts.hive import join_report

    report = join_report.graded({"checks": {"brain": True}})
    assert report["grade"] == "failed"
    assert set(report["misses"]) == set(passing()) - {"brain"}


def test_report_is_execution_scoped_and_exit_is_preserved(monkeypatch):
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", generation=3, hive="worker")
    report = join_report.start(redis, "swarm", agent, "session", passing(), {"home": "/render"}, 1000)
    assert report["started_at"] == report["heartbeat_at"] == 1000
    assert report["session_id"] == "session"
    assert report["generation"] == 3
    assert report["task"] == "task"
    assert report["status"] == "running"
    assert join_report.read(redis, agent) == report
    assert join_report.read(redis, replace(agent, execution_id="next")) == {}
    ended = join_report.end(redis, "worker", "execution", "session", "logout", "exited", 2000)
    assert ended["exit_reason"] == "logout"
    assert ended["status"] == "exited"
    assert ended["ended_at"] == 2000

    def probe(*args):
        pytest.fail("ended reports must not be probed")

    monkeypatch.setattr(join_report, "cheap_checks", probe)
    join_report.heartbeat(redis, "worker", 500000)
    assert join_report.read(redis, agent) == ended
    assert redis.hgetall(join_report.key("worker")) == {}


def test_heartbeat_refreshes_cheap_checks_at_cadence(monkeypatch):
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", hive="worker")
    join_report.start(redis, "swarm", agent, "session", {**passing(), "pane": False, "brain": False}, {}, 1000)
    calls = []
    monkeypatch.setattr(
        join_report, "cheap_checks", lambda *args: calls.append(args) or {"pane": False, "brain": False}
    )
    join_report.heartbeat(redis, "worker", 1001)
    assert calls == []
    join_report.heartbeat(redis, "worker", 181000)
    assert len(calls) == 1
    report = join_report.read(redis, agent)
    assert report["heartbeat_at"] == 181000
    assert report["grade"] == "failed"
    assert report["checks"]["github"] is True
    assert report["misses"] == {"pane": {"required": True}, "brain": {"required": False}}


def test_old_session_cannot_end_current_report():
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", hive="worker")
    report = join_report.start(redis, "swarm", agent, "new", passing(), {}, 1000)
    assert join_report.end(redis, "worker", "execution", "old", "logout", "exited", 2000) == {}
    assert join_report.read(redis, agent) == report


@pytest.mark.parametrize("replacement", [False, True])
def test_exit_rechecks_session_identity_after_a_concurrent_write(monkeypatch, replacement):
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", hive="worker")
    join_report.start(redis, "sw", agent, "old", passing(), {}, 1000)
    original = redis.pipeline
    changed = False

    def pipeline(*args, **kwargs):
        pipe = original(*args, **kwargs)
        execute = pipe.execute

        def conflict(*args, **kwargs):
            nonlocal changed
            if not changed:
                changed = True
                if replacement:
                    join_report.start(redis, "sw", agent, "new", passing(), {}, 1500)
                else:
                    redis.hset(join_report.key("worker"), "other", "{}")
            return execute(*args, **kwargs)

        pipe.execute = conflict
        return pipe

    monkeypatch.setattr(redis, "pipeline", pipeline)
    result = join_report.end(redis, "worker", "execution", "old", "logout", 0, 2000)
    current = join_report.read(redis, agent)
    assert changed
    if replacement:
        assert result == {}
        assert current["session_id"] == "new"
        assert current["status"] == "running"
        assert "ended_at" not in current
    else:
        assert current == result
        assert current["exit_reason"] == "logout"
        assert current["status"] == 0
        assert current["ended_at"] == 2000


def test_report_summary_retains_grade_misses_heartbeat_and_exit():
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", hive="worker")
    checks = passing()
    checks["brain"] = False
    join_report.start(redis, "sw", agent, "session", checks, {}, 1000)
    join_report.end(redis, "worker", "execution", "session", "logout", 0, 2000)
    local = AgentRecord("local", "eng", "other")
    assert (
        join_report.text(redis, [local, agent])
        == "hive join  engineer\tpartial\tmisses=brain (optional)\theartbeat=1000\texit=logout\tstatus=0\n"
    )
    assert join_report.listing(redis, "worker") == []


def test_real_cheap_heartbeat_preserves_expensive_start_evidence(tmp_path):
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", hive="worker")
    context = {
        "home": str(tmp_path / "missing"),
        "profile": "engineer",
        "harness": "claude",
        "pane": "",
        "transcript_dir": "",
    }
    missing = dict.fromkeys(("transcript", "profile", "settings", "pane", "brain"), False)
    join_report.start(redis, "sw", agent, "session", {**passing(), **missing}, context, 1000)
    join_report.heartbeat(redis, "worker", 181000)
    report = join_report.read(redis, agent)
    assert report["grade"] == "failed"
    assert report["heartbeat_at"] == 181000
    assert report["checks"]["github"] is True
    assert report["checks"]["ledger_join"] is True
    assert report["checks"]["ledger_write"] is True
    assert report["misses"] == {
        "transcript": {"required": True},
        "profile": {"required": True},
        "settings": {"required": True},
        "pane": {"required": True},
        "brain": {"required": False},
    }


def test_report_key_host_and_identity_edges():
    from fakeredis import FakeRedis

    from scripts.hive import join_report, registry
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    assert join_report.key("worker") == registry.key("worker") + ":join-reports"
    placed = AgentRecord("engineer", "eng", "task", runtime_target={"host_id": "worker"})
    assert join_report.host(placed) == "worker"
    assert join_report.host(AgentRecord("local", "eng", "task")) == ""
    redis.hset(join_report.key("worker"), "", json.dumps({"generation": 0, "session_id": "stale"}))
    assert join_report.read(redis, AgentRecord("engineer", "eng", "task", hive="worker")) == {}
    assert join_report.end(redis, "worker", "absent", "session", "logout", 0, 2000) == {}


def test_repeated_start_of_one_session_keeps_the_first_report():
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", hive="worker")
    first = join_report.start(redis, "sw", agent, "session", passing(), {}, 1000)
    assert join_report.start(redis, "sw", agent, "session", {}, {}, 2000) == first
    assert join_report.read(redis, agent) == first


def test_summary_names_each_miss_with_its_kind_and_text_lists_every_agent():
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    failed = join_report.graded(
        {"agent": "one", "heartbeat_at": 5, "checks": {**passing(), "pane": False, "brain": False}}
    )
    assert join_report.summary(failed) == "one\tfailed\tmisses=pane (required), brain (optional)\theartbeat=5"
    redis = FakeRedis(decode_responses=True)
    agents = [AgentRecord(name, "eng", name, execution_id=name, hive="worker") for name in ("one", "two")]
    for agent in agents:
        join_report.start(redis, "sw", agent, "session", passing(), {}, 1000)
    assert join_report.text(redis, agents) == (
        "hive join  one\tcomplete\tmisses=none\theartbeat=1000\nhive join  two\tcomplete\tmisses=none\theartbeat=1000\n"
    )


def test_heartbeat_waits_a_full_cadence_from_an_epoch_heartbeat(monkeypatch):
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", hive="worker")
    join_report.start(redis, "sw", agent, "session", passing(), {}, 1_000_000_000)
    monkeypatch.setattr(join_report, "cheap_checks", lambda *args: pytest.fail("probed before its cadence"))
    join_report.heartbeat(redis, "worker", 1_000_000_001)
    assert join_report.read(redis, agent)["heartbeat_at"] == 1_000_000_000


def _two_running(redis):
    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    agents = [AgentRecord(name, "eng", name, execution_id=name, hive="worker") for name in ("one", "two")]
    for agent in agents:
        join_report.start(redis, "sw", agent, "session", passing(), {}, 1000)
    return agents


def test_heartbeat_skips_an_ended_report_and_refreshes_the_next(monkeypatch):
    from fakeredis import FakeRedis

    from scripts.hive import join_report

    redis = FakeRedis(decode_responses=True)
    ended, running = _two_running(redis)
    join_report.end(redis, "worker", ended.execution_id, "session", "logout", 0, 2000)
    monkeypatch.setattr(join_report, "cheap_checks", lambda *args: {})
    join_report.heartbeat(redis, "worker", 181000)
    assert join_report.read(redis, ended)["heartbeat_at"] == 1000
    assert join_report.read(redis, running)["heartbeat_at"] == 181000


def test_heartbeat_leaves_a_report_changed_during_its_probe_and_refreshes_the_next(monkeypatch):
    from fakeredis import FakeRedis

    from scripts.hive import join_report

    redis = FakeRedis(decode_responses=True)
    changed, running = _two_running(redis)

    def probe(client, report):
        if report["agent"] == changed.name:
            join_report.end(redis, "worker", changed.execution_id, "session", "logout", 0, 2000)
        return {}

    monkeypatch.setattr(join_report, "cheap_checks", probe)
    join_report.heartbeat(redis, "worker", 181000)
    assert join_report.read(redis, changed)["status"] == 0
    assert join_report.read(redis, changed)["heartbeat_at"] == 1000
    assert join_report.read(redis, running)["heartbeat_at"] == 181000


def test_heartbeat_yields_to_a_concurrent_write_and_refreshes_the_next(monkeypatch):
    from fakeredis import FakeRedis

    from scripts.hive import join_report

    redis = FakeRedis(decode_responses=True)
    raced, running = _two_running(redis)
    monkeypatch.setattr(join_report, "cheap_checks", lambda *args: {})
    original = redis.pipeline
    raced_once = []

    def pipeline(*args, **kwargs):
        pipe = original(*args, **kwargs)
        execute = pipe.execute

        def conflict(*args, **kwargs):
            if not raced_once:
                raced_once.append(True)
                join_report.end(redis, "worker", raced.execution_id, "session", "logout", 0, 2000)
            return execute(*args, **kwargs)

        pipe.execute = conflict
        return pipe

    monkeypatch.setattr(redis, "pipeline", pipeline)
    join_report.heartbeat(redis, "worker", 181000)
    assert join_report.read(redis, raced)["status"] == 0
    assert join_report.read(redis, raced)["heartbeat_at"] == 1000
    assert join_report.read(redis, running)["heartbeat_at"] == 181000


def test_heartbeat_skips_a_report_removed_during_its_probe(monkeypatch):
    from fakeredis import FakeRedis

    from scripts.hive import join_report

    redis = FakeRedis(decode_responses=True)
    removed, running = _two_running(redis)

    def probe(client, report):
        if report["agent"] == removed.name:
            redis.hdel(join_report.key("worker"), removed.execution_id)
        return {}

    monkeypatch.setattr(join_report, "cheap_checks", probe)
    join_report.heartbeat(redis, "worker", 181000)
    assert join_report.read(redis, removed) == {}
    assert join_report.read(redis, running)["heartbeat_at"] == 181000


def test_summary_prints_the_reason_of_each_ledger_miss():
    from scripts.hive import join_report

    refused = {"error": "LedgerRefused", "status": 403, "message": "ledger sw: server refused: 403 no"}
    unreachable = {"error": "SwarmError", "status": None, "message": "ledger sw: ledger server not answering"}
    report = join_report.graded(
        {
            "agent": "one",
            "heartbeat_at": 5,
            "checks": {
                **passing(),
                "ledger_join": False,
                "ledger_write": False,
                "errors": {"ledger_join": unreachable, "ledger_write": refused},
            },
        }
    )
    assert report["misses"]["ledger_write"] == {"required": True, "reason": refused}
    assert join_report.summary(report) == (
        "one\tfailed\tmisses=ledger_join (required: SwarmError ledger sw: ledger server not answering), "
        "ledger_write (required: LedgerRefused 403 ledger sw: server refused: 403 no)\theartbeat=5"
    )


def test_ledger_retry_keeps_the_latest_reason_and_drops_it_on_recovery(monkeypatch):
    from scripts.hive import join_checks, join_report

    redis, agent, before = retry_report()
    refused = {"error": "LedgerRefused", "status": 403, "message": "refused"}
    checks = {"ledger_join": True, "ledger_write": False, "errors": {"ledger_write": refused}}
    monkeypatch.setattr(join_checks, "ledger_checks", lambda report: checks)
    join_report.retry_ledger(redis, agent, "session", 31_000)
    failed = join_report.read(redis, agent)
    assert failed["checks"]["errors"] == {"ledger_write": refused}
    assert failed["misses"] == {"ledger_write": {"required": True, "reason": refused}}
    checks = {"ledger_join": True, "ledger_write": True}
    join_report.retry_ledger(redis, agent, "session", 61_000)
    recovered = join_report.read(redis, agent)
    assert "errors" not in recovered["checks"]
    assert recovered["grade"] == "complete"


STORE_TIMEOUT = {"error": "TimeoutError", "status": None, "message": "Timeout reading from socket", "duration_ms": 5003}
LEDGER_REFUSED = {"error": "LedgerRefused", "status": 403, "message": "refused"}


def report_with_errors(checks: dict[str, Any], errors: dict[str, Any]) -> tuple[Any, Any]:
    from fakeredis import FakeRedis

    from scripts.hive import join_report
    from scripts.swarm.store import AgentRecord

    redis = FakeRedis(decode_responses=True)
    agent = AgentRecord("engineer", "eng", "task", execution_id="execution", generation=3, hive="worker")
    stored = {**passing(), **checks, "errors": errors}
    join_report.start(redis, "swarm", agent, "session", stored, {"home": "/render"}, 1000)
    return redis, agent


@pytest.mark.feature("launch-check-store-error")
def test_a_ledger_retry_keeps_the_store_error(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import join_checks, join_report

    redis, agent = report_with_errors(
        {"redis_status": False, "ledger_write": False}, {"redis_status": STORE_TIMEOUT, "ledger_write": LEDGER_REFUSED}
    )
    monkeypatch.setattr(join_checks, "ledger_checks", lambda report: {"ledger_join": True, "ledger_write": True})
    join_report.retry_ledger(redis, agent, "session", 31_000)

    report = join_report.read(redis, agent)
    assert report["checks"]["errors"] == {"redis_status": STORE_TIMEOUT}
    assert report["misses"] == {"redis_status": {"required": True, "reason": STORE_TIMEOUT}}


@pytest.mark.feature("launch-check-store-error")
def test_a_heartbeat_keeps_the_ledger_error_and_drops_the_error_of_a_recovered_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import join_report

    redis, agent = report_with_errors(
        {"redis_status": False, "redis_verdict": False, "ledger_write": False},
        {"redis_status": STORE_TIMEOUT, "redis_verdict": STORE_TIMEOUT, "ledger_write": LEDGER_REFUSED},
    )
    later = {**STORE_TIMEOUT, "duration_ms": 7001}
    fresh = {
        "redis_claim": False,
        "redis_status": True,
        "redis_verdict": False,
        "errors": {"redis_claim": later, "redis_verdict": later},
    }
    monkeypatch.setattr(join_report, "cheap_checks", lambda *_: fresh)
    join_report.heartbeat(redis, "worker", 181_000)

    report = join_report.read(redis, agent)
    assert report["checks"]["errors"] == {"redis_verdict": later, "ledger_write": LEDGER_REFUSED}
    assert report["checks"]["redis_claim"] is True
    assert report["misses"] == {
        "ledger_write": {"required": True, "reason": LEDGER_REFUSED},
        "redis_verdict": {"required": True, "reason": later},
    }
    assert "redis_verdict (required: TimeoutError Timeout reading from socket after 7001 ms)" in join_report.summary(
        report
    )


@pytest.mark.feature("launch-check-store-error")
def test_a_heartbeat_leaves_no_error_once_every_check_recovered(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import join_report

    redis, agent = report_with_errors({"redis_status": False}, {"redis_status": STORE_TIMEOUT})
    monkeypatch.setattr(join_report, "cheap_checks", lambda *_: {"redis_status": True})
    join_report.heartbeat(redis, "worker", 181_000)

    report = join_report.read(redis, agent)
    assert not report["checks"]["errors"]
    assert report["checks"]["redis_status"] is True
    assert report["misses"].keys() <= {"brain"}
