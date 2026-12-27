"""The claim fence of a hive worker over a real server, with the login and the settings the hive gives the worker."""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hooks import common
from hooks.context import claim_fence
from scripts.hive import nats_grant
from tests.events.test_scoped_nats import hub as hub
from tests.hive.test_nats_grant import signer as signer

pytestmark = [pytest.mark.unit, pytest.mark.wall_clock]
CALL = {"hook_event_name": "PreToolUse"}


@pytest.fixture
def rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "hooks.log"
    monkeypatch.setattr(common, "LOG_FILE", str(path))
    monkeypatch.setattr(common, "LOG_ENABLED", True)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    return path


@pytest.fixture
def ended(monkeypatch: pytest.MonkeyPatch) -> Mock:
    kill = Mock()
    monkeypatch.setattr(claim_fence, "terminate", kill)
    monkeypatch.setattr(claim_fence, "agent_pid", lambda: 4321)
    monkeypatch.setattr(claim_fence, "CACHE_SECONDS", 0.0)
    return kill


def worker(monkeypatch: pytest.MonkeyPatch, folder: Path, signer: Any, granted: str, revision: int) -> None:
    login = folder / "worker.creds"
    login.write_text(nats_grant.mint(replace(signer, member_swarms={"m1": (granted,)}), "m1"))
    for name, value in {
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": signer.url,
        "AGENTIHOOKS_BUS_CREDENTIALS": str(login),
        "AGENTIHOOKS_BUS_BIND": "1",
        "AGENTIHOOKS_BUS_SCOPED": "1",
        "AGENTIHOOKS_SWARM": "rig",
        "AGENTIHOOKS_AGENT_NAME": "engineer@a1b2c3-0004",
        "AGENTIHOOKS_CLAIM_FENCE": json.dumps({"key": "claim-a", "revision": revision}),
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.feature("claim-fence-ends-a-stale-worker")
def test_a_worker_ends_once_its_claim_is_taken_over(
    hub: Any, signer: Any, ended: Mock, rows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claims = hub.for_swarm("rig").state("spoke-work")
    revision = claims.create("claim-a", b'{"state": "launching"}')
    held = json.dumps({"state": "started", "claim_revision": revision}).encode()
    current = claims.update("claim-a", held, revision)
    worker(monkeypatch, tmp_path, signer, "rig", revision)
    assert claim_fence.owned(json.dumps({"key": "claim-a", "revision": revision})) is True
    assert claim_fence.check(CALL) is None
    ended.assert_not_called()
    claims.update("claim-a", b'{"state": "launching"}', current)
    assert claim_fence.check(CALL) == "Claim ownership of engineer@a1b2c3-0004 changed; this agent is ending."
    ended.assert_called_once_with(4321)
    assert not rows.exists()


@pytest.mark.feature("claim-fence-ends-a-stale-worker")
def test_a_read_the_server_refuses_leaves_one_row_and_ends_nobody(
    hub: Any, signer: Any, ended: Mock, rows: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hub.for_swarm("rig").state("spoke-work").create("claim-a", b'{"state": "ready"}')
    hub.for_swarm("other").state("spoke-work")
    worker(monkeypatch, tmp_path, signer, "other", 1)
    assert claim_fence.check(CALL) is None
    assert claim_fence.check(CALL) is None
    ended.assert_not_called()
    [row] = [json.loads(line) for line in rows.read_text().splitlines()]
    assert row["message"] == "claim fence read refused"
    assert "permissions violation" in row["payload"]["refusal"]
    assert row["payload"]["swarm"] == "rig"
