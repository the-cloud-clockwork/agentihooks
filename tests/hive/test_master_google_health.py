import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from hooks import config
from scripts import openbao_kv
from scripts.hive import join_report, master_google
from scripts.swarm.store import AgentRecord
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


@pytest.fixture
def failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[master_google.Holder, StoreDouble, SimpleNamespace, AgentRecord, int]:
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setattr(master_google, "_hide", lambda: None)

    def grant(
        environ: Mapping[str, str], identified: Callable[[str, str, int], None] | None = None
    ) -> openbao_kv.OpenBao:
        if identified is not None:
            identified("rig", "execution", 3)
        return openbao_kv.OpenBao("http://unused", "fixture")

    def refuse(bao: openbao_kv.OpenBao) -> None:
        raise openbao_kv.OpenBaoError(403, "must-never-leave-the-holder")

    monkeypatch.setattr(master_google, "_granted", grant)
    monkeypatch.setattr(openbao_kv, "renew_self", refuse)
    holder = master_google.Holder()
    assert holder.ask({}) == ""
    for _ in range(3):
        holder.renew()
    redis = StoreDouble()
    agent = AgentRecord("master@fixture", "master", "", execution_id="execution", generation=3, hive="worker")
    store = SimpleNamespace(redis=redis, agents=lambda slug: [agent])
    at = int(time.time() * 1000)
    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    join_report.start(redis, "rig", agent, "session", checks, {}, at)
    monkeypatch.setattr(join_report, "cheap_checks", lambda *args: {})
    monkeypatch.setattr(join_report, "running_executions", lambda *args: {("rig", "execution", 3)})
    return holder, redis, store, agent, at


@pytest.mark.feature("master-google-renewal-health")
def test_heartbeat_carries_consecutive_failures_to_remote_health_and_clears_on_recovery(
    failure: tuple[master_google.Holder, StoreDouble, SimpleNamespace, AgentRecord, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    holder, redis, store, agent, at = failure
    join_report.heartbeat(redis, "worker", at + join_report.HEARTBEAT_MS)
    diagnostic = join_report.read(redis, agent)["master_google"]
    assert diagnostic == {"count": 3, "error": "OpenBaoError", "status": 403}
    from scripts.hive import master_google_findings

    [finding] = master_google_findings.findings(store, "rig")
    assert finding.measure == 3
    assert "3 consecutive" in finding.summary
    assert finding.evidence == ("last error: OpenBaoError", "HTTP status: 403")
    assert "must-never-leave-the-holder" not in str(finding.as_dict())
    monkeypatch.setattr(openbao_kv, "renew_self", lambda bao: None)
    holder.renew()
    join_report.heartbeat(redis, "worker", at + 2 * join_report.HEARTBEAT_MS)
    assert join_report.read(redis, agent)["master_google"]["count"] == 0
    assert master_google_findings.findings(store, "rig") == []


@pytest.mark.feature("master-google-renewal-health")
@pytest.mark.parametrize("ended", [False, True])
def test_replaced_and_ended_sessions_raise_no_google_finding(
    failure: tuple[master_google.Holder, StoreDouble, SimpleNamespace, AgentRecord, int], ended: bool
) -> None:
    _, redis, store, agent, at = failure
    join_report.heartbeat(redis, "worker", at + join_report.HEARTBEAT_MS)
    assert join_report.read(redis, agent)["master_google"]["count"] == 3
    from scripts.hive import master_google_findings

    if ended:
        join_report.end(redis, "worker", "execution", "session", "done", "finished", at + 1)
    else:
        store.agents = lambda slug: [replace(agent, generation=4)]
    assert master_google_findings.findings(store, "rig") == []


@pytest.mark.feature("master-google-renewal-health")
def test_a_dead_holder_leaves_no_current_failure_in_the_heartbeat(
    failure: tuple[master_google.Holder, StoreDouble, SimpleNamespace, AgentRecord, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, redis, _, agent, at = failure
    join_report.heartbeat(redis, "worker", at + join_report.HEARTBEAT_MS)
    assert join_report.read(redis, agent)["master_google"]["count"] == 3

    def gone(pid: int, number: int) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(master_google.os, "kill", gone)
    join_report.heartbeat(redis, "worker", at + 2 * join_report.HEARTBEAT_MS)
    assert join_report.read(redis, agent)["master_google"] == {}
