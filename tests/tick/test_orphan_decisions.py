from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.tick.steps import agents

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("known", "claimant", "awaiting", "reopened", "reason"),
    [
        (True, "owner", "merge", True, "owner-known"),
        (False, "owner", "merge", True, "claim-held"),
        (False, None, "merge", True, "awaiting-merge"),
        (False, None, "", True, "reopened"),
        (False, None, "", False, "state-changed"),
    ],
)
@pytest.mark.feature("swarm-tick-events-orphans")
def test_each_pull_request_orphan_decision_is_logged_without_changing_recovery(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    known: bool,
    claimant: str | None,
    awaiting: str,
    reopened: bool,
    reason: str,
) -> None:
    store = SimpleNamespace(
        agents=Mock(return_value=[SimpleNamespace(name="owner")] if known else []),
        claimant=Mock(return_value=claimant),
    )
    row = {"state": "pr", "claimed_by": "owner", "claim_generation": 7, "awaiting": awaiting}
    rows = {"task": row}
    ledger = object()
    reopen = Mock(return_value=reopened)
    monkeypatch.setattr(agents, "_reopen_orphan", reopen)

    actions = agents._orphans("sw", store, ledger, rows)

    assert actions == (["task task had no agent, reopened"] if reason == "reopened" else [])
    assert capsys.readouterr().err.splitlines() == [
        f"orphan decision task=task owner='owner' generation=7 awaiting={awaiting!r} reason={reason}"
    ]
    if known:
        store.claimant.assert_not_called()
    else:
        store.claimant.assert_called_once_with("sw", "task")
    if reason in ("reopened", "state-changed"):
        reopen.assert_called_once_with("sw", ledger, rows, "task")
    else:
        reopen.assert_not_called()


@pytest.mark.parametrize("state", ["open", "claimed", "done"])
@pytest.mark.feature("swarm-tick-events-orphans")
def test_orphan_decision_diagnostics_are_limited_to_pull_request_rows(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], state: str
) -> None:
    store = SimpleNamespace(agents=Mock(return_value=[]), claimant=Mock(return_value=None))
    reopen = Mock(return_value=True)
    monkeypatch.setattr(agents, "_reopen_orphan", reopen)

    actions = agents._orphans("sw", store, object(), {"task": {"state": state}})

    assert actions == (["task task had no agent, reopened"] if state == "claimed" else [])
    assert capsys.readouterr().err == ""
    assert store.claimant.call_count == int(state == "claimed")
    assert reopen.call_count == int(state == "claimed")


@pytest.mark.feature("swarm-tick-events-orphans")
def test_pull_request_diagnostics_keep_the_inputs_read_before_reopening(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store = SimpleNamespace(agents=Mock(return_value=[]), claimant=Mock(return_value=None))
    row = {"state": "pr", "claimed_by": "owner", "claim_generation": 7, "awaiting": ""}

    def reopen(*args: object) -> bool:
        row.update(state="open", claimed_by="", claim_generation=8)
        return True

    monkeypatch.setattr(agents, "_reopen_orphan", reopen)

    assert agents._orphans("sw", store, object(), {"task": row}) == ["task task had no agent, reopened"]
    assert capsys.readouterr().err.splitlines() == [
        "orphan decision task=task owner='owner' generation=7 awaiting='' reason=reopened"
    ]
