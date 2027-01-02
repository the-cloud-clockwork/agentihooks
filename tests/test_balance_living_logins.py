"""The balance table lists only accounts with a login or a session, and a login long expired is removed where it is
saved."""

from pathlib import Path

import pytest

from scripts import agents_quota, aicode_tokens, codex_refresh, codex_router
from tests.codex_fakes import DAY, NOW, FakeBao, access_token, jwt
from tests.test_codex_refresh import BAO_ENV, FLAG, OPENBAO_STORE, Grant, _account, _home, _run
from tests.test_codex_refresh import _installed_authority as _installed_authority

pytestmark = pytest.mark.unit
TOKEN, REFRESH = "AH_CX_TOKEN_alpha", "AH_CX_REFRESH_alpha"


def expired(days: float) -> dict[str, str]:
    claims = {"exp": int(NOW - days * DAY), codex_router.OPENAI_AUTH_CLAIM: {"chatgpt_account_id": "acct-9"}}
    return {TOKEN: jwt(claims)}


def shown(environ: dict[str, str], sessions: dict[str, int]) -> list[tuple[str, str, int]]:
    rows = agents_quota.with_unrouted([], environ, sessions, NOW)
    return [(row.account, row.state, row.sessions) for row in rows]


@pytest.mark.feature("balance-living-logins")
def test_a_login_expired_for_over_seven_days_leaves_the_table() -> None:
    assert shown(expired(7), {}) == [("alpha", agents_quota.EXPIRED, 0)]
    assert shown(expired(7.01), {}) == []
    assert shown(expired(40), {"alpha": 1}) == [("alpha", agents_quota.EXPIRED, 1)]


@pytest.mark.feature("balance-living-logins")
def test_the_last_line_names_each_account_behind_its_number() -> None:
    rows = [agents_quota.QuotaRow("claude", "alpha", "ERROR", 1, None, None, None, "log")]
    sessions = {"claude": {"alpha": 1, "other": 2}, "codex": {"default": 3, "idle": 0}}
    found = agents_quota.unlisted_sessions(rows, sessions)
    table = agents_quota.render(rows, now=0, unlisted=found).splitlines()
    assert table[-1] == "+5 sessions on unlisted account names: claude other 2, codex default 3"


@pytest.mark.feature("balance-living-logins")
def test_an_account_whose_read_failed_keeps_its_error_row() -> None:
    from scripts.claude_quota_balancer import ProbeResult, QuotaWindow

    failed = ProbeResult("alpha", "", "ERROR", None, QuotaWindow(), QuotaWindow())
    table = agents_quota.render(agents_quota.claude_rows([failed], {"alpha": 2}, now=NOW), int(NOW)).splitlines()
    assert table[2].split()[:6] == ["1", "claude", "alpha", "subscription", "ERROR", "2/-"]


def block(value: str) -> Path:
    aicode_tokens.write_rc(aicode_tokens.rc_file(), {TOKEN: value, "AH_CX_TOKEN_beta": access_token(8)})
    return aicode_tokens.rc_file()


@pytest.mark.feature("balance-living-logins")
def test_a_refused_login_expired_for_over_seven_days_is_removed_everywhere(capsys: pytest.CaptureFixture[str]) -> None:
    _account("alpha", -8)
    _account("beta", 8)
    rc, bao = block(access_token(-8)), FakeBao({TOKEN: access_token(-8), REFRESH: "rt-alpha", "OTHER": "o"})
    assert _run([], {**FLAG, **BAO_ENV}, Grant(fail=["rt-alpha"]), bao) == 1
    assert not _home("alpha").exists() and _home("beta").exists()
    assert TOKEN not in rc.read_text() and "AH_CX_TOKEN_beta" in rc.read_text()
    assert bao.data == {"OTHER": "o"}
    assert "alpha: login expired 8 days ago and cannot be renewed; removing its saved copies" in capsys.readouterr().out


@pytest.mark.feature("balance-living-logins")
@pytest.mark.parametrize(("days", "status"), [(-6.9, 400), (-8, 0), (-8, 500)])
def test_a_login_stays_within_the_seven_days_and_while_the_login_server_gives_no_refusal(
    days: float, status: int
) -> None:
    def grant(refresh_token: str) -> dict[str, str]:
        raise codex_refresh.GrantError(status, "invalid_grant")

    _account("alpha", days)
    assert _run([], FLAG, grant) == 1
    assert _home("alpha").exists()


@pytest.mark.feature("balance-living-logins")
def test_a_forced_renewal_removes_nothing() -> None:
    _account("alpha", -8)
    assert _run(["--force", "alpha"], FLAG, Grant(fail=["rt-alpha"])) == 1
    assert _home("alpha").exists()


@pytest.mark.feature("balance-living-logins")
def test_a_login_that_openbao_holds_newer_is_not_removed() -> None:
    _account("alpha", -8)
    bao = FakeBao({TOKEN: access_token(5), REFRESH: "rt-newer"})
    assert _run([], {**FLAG, **BAO_ENV}, Grant(fail=["rt-alpha"]), bao) == 1
    assert _home("alpha").exists() and bao.data[REFRESH] == "rt-newer"


@pytest.mark.feature("balance-living-logins")
def test_the_openbao_store_removes_its_refused_login_too() -> None:
    bao = FakeBao({TOKEN: access_token(-8), REFRESH: "rt-alpha", "OTHER": "o"})
    assert _run([], {**FLAG, **BAO_ENV, **OPENBAO_STORE}, Grant(fail=["rt-alpha"]), bao) == 1
    assert bao.data == {"OTHER": "o"}


@pytest.mark.feature("balance-living-logins")
def test_an_exported_token_nothing_can_renew_is_removed_after_seven_days() -> None:
    rc = block(access_token(-8))
    assert _run([], {**FLAG, TOKEN: access_token(-8)}) == 0
    assert TOKEN not in rc.read_text()


@pytest.mark.feature("balance-living-logins")
@pytest.mark.parametrize("stored", [{"OTHER": "o"}, {TOKEN: access_token(-8), REFRESH: "r"}])
def test_a_machine_that_renews_nothing_removes_its_own_copies_only(stored: dict[str, str]) -> None:
    _account("alpha", -8)
    rc, bao = block(access_token(-8)), FakeBao(dict(stored))
    assert codex_refresh.take_over(BAO_ENV, codex_refresh.Deps(opener=bao, now=lambda: NOW)) == 0
    assert not _home("alpha").exists()
    assert TOKEN not in rc.read_text()
    assert bao.data == stored


@pytest.mark.feature("balance-living-logins")
def test_a_machine_that_renews_nothing_keeps_a_login_inside_the_seven_days() -> None:
    _account("alpha", -8)
    rc = block(access_token(-6))
    assert codex_refresh.take_over(BAO_ENV, codex_refresh.Deps(opener=FakeBao({"O": "o"}), now=lambda: NOW)) == 0
    assert _home("alpha").exists() and TOKEN in rc.read_text()
