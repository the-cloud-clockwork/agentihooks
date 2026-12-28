from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.tick.steps import agents
from tests.hive.test_reports import LAUNCHED, _publish
from tests.hive.test_reports import remote as remote


@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED, "harness": "codex"}], indirect=True)
@pytest.mark.feature("tick-retires-dead-hosted-codex-pane")
def test_a_dead_hosted_codex_pane_releases_its_claim_in_one_reap(remote: SimpleNamespace) -> None:
    agent = remote.agent
    _publish(remote, state="dead")
    now = LAUNCHED + 1
    remote.store.claim("fixture", "task", agent.name, 60_000)
    rows = {"task": {"state": "claimed", "claimed_by": agent.name}}
    ledger = Mock()
    ledger.update_task.return_value = {"state": "open", "claimed_by": ""}

    assert remote.runtime.observe(agent).state == "dead"
    assert agents._remote_gone_reason("fixture", remote.store, remote.runtime, agent, now) == "its hive pane is gone"
    assert agents._reap("fixture", remote.store, ledger, remote.runtime, rows, now)
    assert remote.store.agents("fixture") == []
    assert remote.store.claimant("fixture", "task") is None
    ledger.update_task.assert_called_once()
    assert ledger.update_task.call_args.args[2] == {"state": "open", "claimed_by": ""}
    assert agents._reap("fixture", remote.store, ledger, remote.runtime, rows, now + 1) == []


@pytest.mark.parametrize("remote", [{"launched_at": LAUNCHED, "harness": "codex"}], indirect=True)
@pytest.mark.parametrize("state", ["unknown", "starting", "working"])
@pytest.mark.feature("tick-retires-dead-hosted-codex-pane")
def test_an_incomplete_or_live_hosted_pane_keeps_its_claim(remote: SimpleNamespace, state: str) -> None:
    _publish(remote, state=state)
    remote.store.claim("fixture", "task", remote.agent.name, 60_000)

    assert agents._remote_gone_reason("fixture", remote.store, remote.runtime, remote.agent, LAUNCHED + 1) == ""
    assert remote.store.claimant("fixture", "task") == remote.agent.name
