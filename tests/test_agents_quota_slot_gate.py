import json
import re

import pytest

from hooks.context import account_sessions
from scripts import agents_quota
from scripts.routing import master_account
from scripts.swarm.store import Unreachable


def _row(harness: str, account: str, week: float | None = 70.0, kind: str = "subscription") -> agents_quota.QuotaRow:
    return agents_quota.QuotaRow(
        harness, account, "NORMAL", 1, 90.0, week, None, "cached", cap=4, kind=kind, master="MASTER live"
    )


@pytest.fixture
def quota_rows(monkeypatch: pytest.MonkeyPatch) -> list[agents_quota.QuotaRow]:
    rows = [
        _row("claude", "active"),
        _row("codex", "active", 20.0),
        _row("claude", "inactive", 60.0),
        _row("claude", "above", 71.0),
        _row("claude", "unknown", None),
        _row("claude", "active", kind="api"),
    ]
    live = [
        master_account.MasterAccount("claude", "active", "live"),
        master_account.MasterAccount("codex", "active", "live"),
        master_account.MasterAccount("claude", "above"),
        master_account.MasterAccount("claude", "unknown"),
    ]
    monkeypatch.setattr(master_account, "load_live", lambda environ: live)
    monkeypatch.setattr(
        master_account, "load_logins", lambda environ: [*live, master_account.MasterAccount("claude", "inactive")]
    )
    monkeypatch.setattr(
        agents_quota, "_claude", lambda refresh, timeout: [row for row in rows if row.agent == "claude"]
    )
    monkeypatch.setattr(agents_quota, "_codex", lambda now, force=False: [row for row in rows if row.agent == "codex"])
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda: {})
    monkeypatch.setattr(account_sessions, "codex_sessions_by_account", lambda: {})
    monkeypatch.setattr(agents_quota.codex_router, "identity_warnings", lambda environ: [])
    monkeypatch.setattr(agents_quota.codex_router, "default_distinction", lambda environ: "")
    return rows


def _table(text: str) -> dict[tuple[str, str, str], list[str]]:
    cells = [re.split(r"\s{2,}", line.strip()) for line in text.splitlines()[2:]]
    return {(row[1], row[2].split()[0], row[3]): row for row in cells}


@pytest.mark.feature("quota-live-slot-gate")
@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("unavailable", [False, True])
def test_live_quota_uses_the_account_slot_gate(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    quota_rows: list[agents_quota.QuotaRow],
    as_json: bool,
    unavailable: bool,
) -> None:
    if unavailable:

        def missing(environ: object) -> list[master_account.MasterAccount]:
            raise Unreachable("master census unavailable")

        monkeypatch.setattr(master_account, "load_live", missing)
    assert agents_quota.main(["--json"] if as_json else []) == 0
    output = capsys.readouterr().out
    expected = ["CLOSED", "CLOSED", "CLOSED" if unavailable else "NORMAL", "NORMAL", "NORMAL", "NORMAL"]
    if as_json:
        found = {(row["agent"], row["account"], row["kind"]): row for row in json.loads(output)}
        assert len(found) == len(quota_rows)
        for row, state in zip(quota_rows, expected, strict=True):
            actual = found[row.agent, row.account, row.kind]
            assert actual["state"] == state
            assert actual["cap"] == (0 if state == "CLOSED" else 4)
            assert actual["master"] == "MASTER live"
            assert bool(actual["reserved"]) == (state == "CLOSED")
            assert actual["harness"] == row.agent
    else:
        table = _table(output)
        assert len(table) == len(quota_rows)
        for row, state in zip(quota_rows, expected, strict=True):
            cells = table[row.agent, row.account, row.kind]
            assert cells[4] == state
            assert cells[7] == ("0" if state == "CLOSED" else "4")
            assert "MASTER live" in cells[2]
            assert ("(reserved)" in cells[2]) == (state == "CLOSED")


@pytest.mark.feature("quota-live-slot-gate")
@pytest.mark.parametrize("fable", [False, True])
def test_current_quota_keeps_the_balance_slot_gate(
    monkeypatch: pytest.MonkeyPatch, quota_rows: list[agents_quota.QuotaRow], fable: bool
) -> None:
    monkeypatch.setattr(
        agents_quota, "claude_rows", lambda *args, **kwargs: [row for row in quota_rows if row.agent == "claude"]
    )
    monkeypatch.setattr(agents_quota, "api_rows", lambda *args: [])
    monkeypatch.setattr(
        agents_quota,
        "_masters",
        lambda harness="": {"claude": master_account.MasterAccount("claude", "active", "live")},
    )
    monkeypatch.setattr(agents_quota, "_master_routes", lambda: {})
    output = agents_quota.current_table([], [], set(), {}, fable, "active")
    cells = _table(output)
    active = cells["claude", "active", "subscription"]
    assert active[4] == "CLOSED"
    assert active[7] == "0"
    assert "MASTER live" in active[2]
    assert "(reserved)" in active[2]
    assert cells["claude", "inactive", "subscription"][4] == "NORMAL"
    assert cells["claude", "active", "api"][4] == "NORMAL"
    assert (("codex", "active", "subscription") in cells) == (not fable)
